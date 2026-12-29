"""Service control and evidence capture for the campaign worker.

Probes are injectable so CPU-only tests can drive them against a fake server.
Tokens always come from engine/usage evidence, never from SSE chunk counts.
"""

from __future__ import annotations

import fcntl
import http.client
import json
import os
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from optimizer_platform.modules.benchmarks.campaign import clamp_timeout  # noqa: F401  (re-export)


# ------------------------------------------------------------------ /proc parsing (R01)

def _stat_fields(stat_text: str) -> list[str] | None:
    """Fields after ``pid (comm)``; rsplit keeps comms with spaces/parens intact."""
    if not stat_text:
        return None
    parts = stat_text.rsplit(") ", 1)
    if len(parts) != 2:
        return None
    fields = parts[1].split()
    return fields or None


def parse_ppid(stat_text: str) -> int | None:
    """PPID is field 4 (index 1 after comm). The old split(") ")[1].split()[2]
    returned PGRP (index 2) and broke on comms containing ") "."""
    fields = _stat_fields(stat_text)
    if fields is None or len(fields) < 2:
        return None
    try:
        return int(fields[1])
    except ValueError:
        return None


def parse_starttime(stat_text: str) -> int | None:
    """Field 22 of /proc/pid/stat: process start time in clock ticks (PID-reuse guard)."""
    fields = _stat_fields(stat_text)
    if fields is None or len(fields) < 20:
        return None
    try:
        return int(fields[19])
    except ValueError:
        return None


class ProcReader:
    """Live /proc reader matching the injectable reader interface."""

    def stat(self, pid: int) -> str | None:
        try:
            return Path(f"/proc/{pid}/stat").read_text()
        except OSError:
            return None

    def cmdline(self, pid: int) -> str | None:
        try:
            return Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace").replace("\0", " ")
        except OSError:
            return None

    def cgroup(self, pid: int) -> str | None:
        try:
            text = Path(f"/proc/{pid}/cgroup").read_text()
            return text.strip().rsplit(":", 1)[-1]
        except OSError:
            return None

    def exe(self, pid: int) -> str | None:
        try:
            return os.readlink(f"/proc/{pid}/exe")
        except OSError:
            return None


def real_proc_scanner():
    """Callable returning {pid: ppid} over the whole live process table."""

    def scan() -> dict[int, int]:
        out: dict[int, int] = {}
        try:
            names = os.listdir("/proc")
        except OSError:
            return out
        for name in names:
            if not name.isdigit():
                continue
            pid = int(name)
            ppid = parse_ppid(ProcReader().stat(pid) or "")
            if ppid is not None:
                out[pid] = ppid
        return out

    return scan


def verify_service_identity(pid: int, *, router_pid: int | None, proc,
                            expected_exe: str | None = None,
                            captured_starttime: int | None = None,
                            expected_cgroup: str | None = None,
                            expected_cmdline_marker: str | None = None) -> tuple[bool, str]:
    """R02: ownership = ancestry + start time + executable (+ cgroup/cmdline when given).

    Returns (ok, reason). Refuses unrelated processes, PID reuse and drift.
    """
    if router_pid is None:
        return False, "router pid unknown"
    stat = proc.stat(pid)
    if stat is None:
        return False, f"proc {pid} missing"
    ppid = parse_ppid(stat)
    if ppid != router_pid:
        return False, f"ppid {ppid} != router {router_pid}: ancestry mismatch"
    if captured_starttime is not None:
        starttime = parse_starttime(stat)
        if starttime is None or starttime != captured_starttime:
            return False, f"starttime {starttime} != captured {captured_starttime}: PID reuse or restart"
    if expected_exe is not None:
        exe = proc.exe(pid)
        if exe is None or os.path.realpath(exe) != os.path.realpath(expected_exe):
            return False, f"exe {exe!r} != expected {expected_exe!r}"
    if expected_cgroup is not None:
        cgroup = proc.cgroup(pid)
        if cgroup is None or expected_cgroup not in cgroup:
            return False, f"cgroup {cgroup!r} does not contain {expected_cgroup!r}"
    if expected_cmdline_marker is not None:
        cmdline = proc.cmdline(pid) or ""
        if expected_cmdline_marker not in cmdline:
            return False, f"cmdline lacks marker {expected_cmdline_marker!r}"
    return True, "ok"


# ------------------------------------------------------------------ GPU leases (R05)

def check_lease_free(path) -> bool:
    """Transient LOCK_NB probe: True when nobody holds the lock. Never holds it."""
    try:
        fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def validate_leases(paths) -> tuple[str, ...]:
    """Contention reasons for every held lease; empty tuple means all free."""
    held = [str(p) for p in paths if not check_lease_free(p)]
    return tuple(f"GPU lease held by another process: {p}" for p in held)


# ------------------------------------------------------------------ process tree (R06)

def tracked_pids(root: int, *, scanner) -> set[int]:
    """All descendants of ``root`` in the current process table (root excluded)."""
    table = scanner()
    children: dict[int, list[int]] = {}
    for pid, ppid in table.items():
        children.setdefault(ppid, []).append(pid)
    out: set[int] = set()
    stack = list(children.get(root, ()))
    while stack:
        pid = stack.pop()
        if pid in out:
            continue
        out.add(pid)
        stack.extend(children.get(pid, ()))
    return out


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def stop_tree_deep(proc: subprocess.Popen, *, scanner=None, sleep=time.sleep,
                   grace: float = 3.0) -> int:
    """Kill the process group AND every tracked descendant, including ones that
    escaped via setsid. A parent exiting does not prove GPU descendants exited."""
    scan = scanner or real_proc_scanner()
    try:
        tree = tracked_pids(proc.pid, scanner=scan)
    except Exception:
        tree = set()
    rc = stop_tree(proc)
    end = time.monotonic() + grace
    while time.monotonic() < end:
        survivors = [p for p in sorted(tree) if _pid_alive(p)]
        if not survivors:
            break
        for p in survivors:
            try:
                os.kill(p, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        sleep(0.2)
    return rc


@dataclass(frozen=True)
class ChatSample:
    final: str
    finish: str | None
    ttft_s: float | None
    wall_s: float
    prompt_tokens: int | None
    output_tokens: int | None
    tool_calls: tuple = ()
    error: str | None = None
    model: str | None = None


def measure_chat(
    host: str,
    port: int,
    model: str,
    messages: list[dict],
    *,
    max_tokens: int = 512,
    limit_s: float = 300.0,
    tools: list[dict] | None = None,
    seed: int | None = None,
    extra: dict | None = None,
    conn_factory=http.client.HTTPConnection,
) -> ChatSample:
    """One streamed chat request; TTFT from the first content delta, tokens from usage."""
    body: dict = {"model": model, "messages": messages, "stream": True,
                  "stream_options": {"include_usage": True}, "max_tokens": max_tokens}
    if tools:
        body["tools"] = tools
    if seed is not None:
        body["seed"] = seed
    if extra:
        body.update(extra)
    final = ""
    finish = None
    ttft = None
    usage = None
    error = None
    reply_model = None
    calls: dict[int, dict] = {}
    started = time.monotonic()
    conn = conn_factory(host, port, timeout=min(90.0, limit_s))
    try:
        conn.request("POST", "/v1/chat/completions",
                     json.dumps(body, ensure_ascii=False).encode(),
                     {"Content-Type": "application/json"})
        resp = conn.getresponse()
        if resp.status != 200:
            error = f"HTTP {resp.status}: {resp.read(300).decode('utf-8', 'replace')}"
        else:
            for raw in resp:
                if time.monotonic() - started > limit_s:
                    error = "client time limit"
                    break
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:") or line == "data: [DONE]":
                    continue
                chunk = json.loads(line[5:])
                if chunk.get("error"):
                    error = json.dumps(chunk["error"], ensure_ascii=False)[:300]
                reply_model = chunk.get("model") or reply_model
                usage = chunk.get("usage") or usage
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    piece = delta.get("content") or delta.get("reasoning_content")
                    if piece and ttft is None:
                        ttft = time.monotonic() - started
                    final += delta.get("content") or ""
                    finish = choice.get("finish_reason") or finish
                    for call in delta.get("tool_calls") or []:
                        slot = calls.setdefault(call.get("index", 0),
                                                {"id": "", "name": "", "arguments": ""})
                        slot["id"] = call.get("id") or slot["id"]
                        fn = call.get("function") or {}
                        slot["name"] += fn.get("name") or ""
                        slot["arguments"] += fn.get("arguments") or ""
    except Exception as exc:  # connection reset, timeout, malformed chunk
        error = repr(exc)
    finally:
        conn.close()
    wall = time.monotonic() - started
    ordered = tuple(calls[i] for i in sorted(calls))
    return ChatSample(final, finish, ttft, wall,
                      (usage or {}).get("prompt_tokens"), (usage or {}).get("completion_tokens"),
                      ordered, error, reply_model)


def draft_evidence(metrics: dict, *, after_epoch: float = 0.0) -> dict:
    """Draft proposal/acceptance counters and decode TPS from engine request records."""
    reqs = [r for r in metrics.get("requests", []) if float(r.get("time", 0)) >= after_epoch]
    offered = sum(int(r.get("drafts_offered") or 0) for r in reqs)
    accepted = sum(int(r.get("drafts_accepted") or 0) for r in reqs)
    decode = [float(r["decode_tok_s"]) for r in reqs if r.get("decode_tok_s") is not None]
    prefill = [float(r["prompt_tokens"]) / (float(r["prompt_ms"]) / 1000.0)
               for r in reqs if r.get("prompt_ms") and r.get("prompt_tokens")]
    return {
        "requests": len(reqs),
        "drafts_offered": offered,
        "drafts_accepted": accepted,
        "draft_acceptance": round(accepted / offered, 4) if offered else None,
        "decode_tok_s": round(sum(decode) / len(decode), 1) if decode else None,
        "prefill_tok_s": round(sum(prefill) / len(prefill), 1) if prefill else None,
    }


def engine_state(metrics: dict) -> dict:
    e = metrics.get("engine") or {}
    return {"model": e.get("model"), "max_context": e.get("max_context"),
            "context": e.get("context"), "spec": e.get("spec"), "kv": e.get("kv"),
            "commit": e.get("commit"), "version": e.get("version")}


def energy_wh(samples: list[tuple[float, float]]) -> float:
    """Trapezoidal integration of (epoch seconds, watts) samples to Wh."""
    total = 0.0
    for (t0, w0), (t1, w1) in zip(samples, samples[1:]):
        total += (w0 + w1) / 2.0 * max(0.0, t1 - t0)
    return round(total / 3600.0, 4)


def percentile(values: list[float], pct: float) -> float | None:
    """Linear-interpolation percentile (same convention as numpy's default)."""
    if not values:
        return None
    s = sorted(values)
    pos = pct / 100.0 * (len(s) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(s) - 1)
    return round(s[lo] + (pos - lo) * (s[hi] - s[lo]), 3)


def latency_summary(durations: list[float]) -> dict:
    return {"p50_s": percentile(durations, 50), "p95_s": percentile(durations, 95),
            "max_s": round(max(durations), 3) if durations else None}


def gpu_probe(command: list[str] | None = None) -> dict:
    """One nvidia-smi sample: memory used, utilization, power draw."""
    cmd = command or ["nvidia-smi", "--query-gpu=memory.used,utilization.gpu,power.draw",
                      "--format=csv,noheader,nounits"]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout
        mem, util, power = (x.strip() for x in out.splitlines()[0].split(","))
        return {"mem_used_mib": int(mem), "util_pct": int(util), "power_w": float(power)}
    except Exception:
        return {}


def gpu_busy(probe=subprocess.run) -> list[tuple[int, int]] | None:
    """Compute apps on the GPU. ``None`` means UNKNOWN (probe failed) and must
    never be treated as FREE; ``[]`` means genuinely free (rc==0, no rows)."""
    try:
        r = probe(["nvidia-smi", "--query-compute-apps=pid,used_memory",
                   "--format=csv,noheader,nounits"],
                  capture_output=True, text=True, timeout=10)
    except Exception:
        return None
    if getattr(r, "returncode", 0) != 0:
        return None
    rows = []
    for line in (r.stdout or "").splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].lstrip("-").isdigit():
            rows.append((int(parts[0]), int(parts[1])))
        elif parts and parts[0]:
            return None  # unparseable output: UNKNOWN, never FREE
    return rows


def ram_used_mib() -> int | None:
    try:
        with open("/proc/meminfo") as fh:
            info = dict(line.split(":", 1) for line in fh if ":" in line)
        total = int(info["MemTotal"].split()[0])
        free = int(info["MemAvailable"].split()[0])
        return (total - free) // 1024
    except Exception:
        return None


def stop_tree(proc: subprocess.Popen, *, sleep=time.sleep) -> int:
    """SIGINT -> SIGTERM -> SIGKILL ladder on the process group; returns last exit code."""
    if proc.poll() is not None:
        return proc.returncode or 0
    for sig, wait in ((signal.SIGINT, 20), (signal.SIGTERM, 15), (signal.SIGKILL, 10)):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            break
        try:
            proc.wait(wait)
            return proc.returncode or 0
        except subprocess.TimeoutExpired:
            continue
    rc = proc.poll()
    return rc if rc is not None else -1


def wait_ready(check, *, timeout_s: float, sleeper=time.sleep, interval: float = 1.0) -> bool:
    """Poll ``check()`` (raising when not ready) until it returns truthy or timeout."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            if check():
                return True
        except Exception:
            pass
        sleeper(interval)
    return False


def sha256_file(path: str, chunk: int = 1 << 20) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()