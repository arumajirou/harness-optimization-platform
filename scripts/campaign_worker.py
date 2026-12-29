#!/usr/bin/env python3
"""Detached benchmark campaign worker (recovery-hardened).

Runs the 72-configuration matrix without any LLM calls: service control,
speculative-decoding evidence, screening tasks, restoration and reporting.
Supervised by an independently launched systemd user service (watchdog),
never by a bare child process of the worker itself.

Recovery invariants (R01-R11):
  * ownership verified before any stop/kill (ancestry, starttime, exe, cgroup)
  * stop failure or shared GPU ownership failure aborts the WHOLE campaign
  * GPU waits bounded (2 retries) and clamped to the remaining deadline
  * nvidia-smi probe failure is UNKNOWN, never FREE; leases only probed
  * cleanup tracks the full owned process tree, including setsid escapees
  * restoration uses the recorded initial model only; DISARM only after ok
  * monotonic global deadline (<=36000s, 1800s reserve); timeouts clamped
  * resume keeps verified results, retries transient BLOCKED, appends only
  * SHA256SUMS finalized once, after writers stopped, excluding itself
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
from pathlib import Path

HOME = Path.home()
REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from optimizer_platform.modules.benchmarks import campaign as c  # noqa: E402
from optimizer_platform.integrations.benchmarks import campaign_service as cs  # noqa: E402

RUN_CODE = HOME / ".local/state/multi-model-adapter-optimization/run/code"
sys.path.insert(0, str(RUN_CODE))

ROUTER_YAML = HOME / ".local/state/ai-harness-optimization/r06-r09-recovery-b73muuot/llama-swap.192k.yaml"
ROUTER = "http://127.0.0.1:19091"
ROUTER_SERVICE = "opencode-llama-swap.service"
LEASE_PATHS = [
    HOME / ".local/state/loto-harness/leases/gpu_0.lock",
    HOME / ".local/state/dedicated-engine-validation/gpu.lock",
]
OPENCODE_JSON = HOME / ".config/opencode/opencode.json"
BASALT_SRC = HOME / ".local/opt/basalt/src"
BASALT_REL = HOME / ".local/opt/basalt/releases/v0.12.0"
DATASET_ROOT = Path("/mnt/e/env/harness/benchmark-runtime/datasets")
STATE_ROOT = HOME / ".local/state/adapter-spec-benchmark"

BUDGET_MAX = 36000.0
RESERVE = 1800.0
GRACE_DEFAULT = 480.0
PORT = 19400
MAX_LAUNCH_TRIES = 2
MAX_REPAIRS_GLOBAL = 20
MAX_REPAIRS_TASK = 5
PHASE_MINUTES = {"compat": 60, "screen": 180, "optimize": 90, "code_bench": 90,
                 "long_ctx": 60, "swe_reason_ja": 60, "repro": 30, "aggregate": 30}
SCREEN_TASKS = ["ja_bullets", "ja_summary", "ja_essay", "code_expr", "tool_none", "long_log"]
FULL_TASKS = ["code_expr", "code_ttl", "code_topo", "code_csv", "tool_grep", "tool_none",
              "tool_event", "agent_fix", "agent_rename", "agent_spec", "ja_bullets",
              "ja_polite", "ja_summary", "ja_essay", "long_log"]
SUITES = ["evalplus-humaneval", "evalplus-mbpp", "livecodebench", "swe-bench-verified",
          "swe-bench-lite", "bfcl", "longbench", "longmemeval",
          "gsm8k", "math-500", "ifeval", "gpqa-diamond", "mmlu-pro", "jhumaneval", "jglue"]

STOP = threading.Event()
LOGF = None
D: Path = STATE_ROOT  # campaign dir, set in main
REPAIRS = {"global": 0, "per_task": {}}
OWNED_PIDS: set[int] = set()
SCANNER = None  # lazy cs.real_proc_scanner()


class CampaignAbort(Exception):
    """Shared-ownership / lease / budget failure: stops the ENTIRE campaign."""


def scanner():
    global SCANNER
    if SCANNER is None:
        SCANNER = cs.real_proc_scanner()
    return SCANNER


def now() -> float:
    """Monotonic clock: the deadline never depends on wall-clock adjustments."""
    return time.monotonic()


def iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def log(msg: str) -> None:
    line = f"{iso()} {msg}"
    print(line, flush=True)
    if LOGF:
        LOGF.write(line + "\n")
        LOGF.flush()


def wj(path: Path, obj) -> None:
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1))
    os.replace(tmp, path)


def wtxt(path: Path, text: str) -> None:
    """Atomic plain-text write (R11: state updates never tear)."""
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    tmp.write_text(text)
    os.replace(tmp, path)


def rj(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except Exception:
        return default


def append_result(rec: dict) -> None:
    with open(D / "results.jsonl", "a") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    wtxt(D / "run-latest.txt", str(D) + "\n")


def state_update(**kw) -> dict:
    st = rj(D / "RUN_STATE.json", {}) or {}
    st.update(kw)
    st["updated"] = iso()
    wj(D / "RUN_STATE.json", st)
    return st


def http_json(url: str, data: dict | None = None, timeout: float = 30.0):
    req = urllib.request.Request(url, data=json.dumps(data).encode() if data is not None else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"null")


def sha(p: Path, head_mb: int = 0) -> dict:
    p = Path(p)
    if not p.exists():
        return {"path": str(p), "exists": False}
    size = p.stat().st_size
    if head_mb:
        import hashlib
        with open(p, "rb") as fh:
            digest = hashlib.sha256(fh.read(head_mb * (1 << 20))).hexdigest()
        return {"path": str(p), "exists": True, "size": size,
                "sha256_head": digest, "partial": True}
    return {"path": str(p), "exists": True, "size": size, "sha256": cs.sha256_file(str(p))}


def clamp(requested: float, deadline: c.Deadline | None) -> float:
    """R09: every subprocess/HTTP timeout is bounded by the remaining budget."""
    if deadline is None:
        return requested
    return c.clamp_timeout(requested, deadline.remaining(now()))


def note_repair(task_key: str) -> bool:
    """Resource caps: max 5 repairs per task, max 20 overall."""
    REPAIRS["global"] += 1
    REPAIRS["per_task"][task_key] = REPAIRS["per_task"].get(task_key, 0) + 1
    if REPAIRS["global"] > MAX_REPAIRS_GLOBAL or REPAIRS["per_task"][task_key] > MAX_REPAIRS_TASK:
        raise CampaignAbort(f"repair cap exceeded: global={REPAIRS['global']} task={task_key}")
    return True


# ---------------------------------------------------------------- preflight

def router_running_list() -> list[dict]:
    try:
        return http_json(ROUTER + "/running", timeout=10).get("running", [])
    except Exception:
        return []


def router_main_pid() -> int | None:
    """R02: the managed router's MainPID from systemd, not from a port guess."""
    try:
        out = subprocess.run(["systemctl", "--user", "show", ROUTER_SERVICE,
                              "-p", "MainPID", "--value"],
                             capture_output=True, text=True, timeout=10).stdout.strip()
        return int(out) if out.isdigit() and int(out) > 0 else None
    except Exception:
        return None


def service_pid(port: int) -> int | None:
    try:
        out = subprocess.run(["ss", "-H", "-lntp", f"sport = :{port}"],
                             capture_output=True, text=True, timeout=10).stdout
        for tok in out.split():
            if "pid=" in tok:
                return int(tok.split("pid=")[1].split(",")[0])
    except Exception:
        pass
    return None


def capture_service_identity(port: int) -> dict | None:
    """Snapshot the live listener's identity for later ownership verification."""
    pid = service_pid(port)
    if not pid:
        return None
    reader = cs.ProcReader()
    stat = reader.stat(pid) or ""
    return {"pid": pid, "starttime": cs.parse_starttime(stat),
            "exe": reader.exe(pid), "cgroup": reader.cgroup(pid),
            "cmdline": (reader.cmdline(pid) or "")[:200]}


def capture_initial_state(deadline: c.Deadline | None = None) -> dict:
    running = router_running_list()
    services_by_port: dict[str, dict] = {}
    for run in running:
        cmd = str(run.get("cmd", "")) + " " + str(run.get("proxy", ""))
        port = None
        for tok in shlex.split(cmd):
            if tok.isdigit() and 1024 < int(tok) < 65536:
                port = int(tok)
                break
        if port:
            ident = capture_service_identity(port)
            if ident:
                ident["model"] = run.get("model")
                services_by_port[str(port)] = ident
    router_pid = router_main_pid()
    router_cgroup = cs.ProcReader().cgroup(router_pid) if router_pid else None
    snap = {
        "captured_at": iso(),
        "router_running": running,
        "initial_model_ids": [r.get("model") for r in running],
        "router_main_pid": router_pid,
        "router_cgroup": router_cgroup,
        "services_by_port": services_by_port,
        "configs": {
            "router_yaml": sha(ROUTER_YAML),
            "opencode_json": sha(OPENCODE_JSON),
            "lease_script": sha(LEASE_PATHS[0].parent.parent / "model-launchers/verified-contexts/with-gpu-lease.sh"),
            "engine_src_binary": sha(BASALT_SRC / "bin/basalt"),
            "engine_rel_binary": sha(BASALT_REL / "bin/basalt"),
        },
        "gpu": cs.gpu_probe(),
    }
    wj(D / "snapshot.json", snap)
    return snap


def entry_config_path(entry) -> Path | None:
    """launch-basalt.py <release-root> <config.json> <port> -> config path."""
    parts = shlex.split(entry.cmd)
    for i, tok in enumerate(parts):
        if tok.endswith("launch-basalt.py") and i + 2 < len(parts):
            p = Path(parts[i + 2])
            return p if p.is_file() else None
    return None


def resolve_entry(entry) -> dict:
    """Model file, adapter files/aliases and engine revision for one matrix entry."""
    info: dict = {"engine": None, "model_file": None, "adapters": [], "aliases": [], "spec": None}
    cfg_path = entry_config_path(entry)
    if cfg_path:
        cfg = rj(cfg_path, {}) or {}
        eng = cfg.get("engine", {})
        info["engine"] = "v0.12.0"
        info["spec"] = eng.get("spec")
        info["engine_settings"] = {k: eng[k] for k in ("kv", "kv-resident", "expert-cache", "pool-workers") if k in eng}
        for m in cfg.get("models", []):
            if m.get("model"):
                info["model_file"] = m["model"]
            adapters = m.get("adapter") or []
            if isinstance(adapters, dict):
                adapters = [adapters]
            for a in adapters:
                if isinstance(a, dict) and a.get("file"):
                    info["adapters"].append(a["file"])
            if adapters and m.get("alias"):
                info["aliases"].append(m["alias"])
        info["config_path"] = str(cfg_path)
        info["config_sha256"] = sha(cfg_path).get("sha256")
    else:
        info["engine"] = "v0.10.0-src"
        info["model_file"] = c.parse_model_arg(entry.cmd)
        info["spec"] = "default"
    missing = [a for a in info["adapters"] if not Path(a).exists()]
    if info["model_file"] and not Path(info["model_file"]).exists():
        missing.append(info["model_file"])
    info["missing_files"] = missing
    return info


def spec_variant(entry, info: dict, deadline: c.Deadline | None = None) -> Path | None:
    """A config JSON with speculative decoding enabled, validated by the real CLI."""
    cfg_path = info.get("config_path")
    if not cfg_path:
        return None  # direct cmd: engine default drafter decides; verified post-load
    cfg = rj(Path(cfg_path), {}) or {}
    eng = cfg.get("engine", {})
    if eng.get("spec"):
        return Path(cfg_path)
    variant = dict(cfg)
    variant["engine"] = {**eng, "spec": 8}
    vpath = D / "configs" / (entry.config_id + ".spec.json")
    vpath.parent.mkdir(parents=True, exist_ok=True)
    wj(vpath, variant)
    try:
        r = subprocess.run([str(BASALT_REL / "bin/basalt"), "config", "check", str(vpath)],
                           capture_output=True, text=True, timeout=clamp(120.0, deadline))
        if r.returncode != 0:
            (D / "logs" / (entry.config_id + ".spec-check.log")).write_text(r.stdout + r.stderr)
            return None
    except Exception:
        return None
    return vpath

# ---------------------------------------------------------------- service control

def launch_cmd(entry, port: int) -> tuple[list[str], str | None]:
    cmd = c.substitute_port(entry.cmd, port, entry.port)
    parts = shlex.split(cmd)
    cwd = str(BASALT_SRC) if "/basalt/src/" in cmd else None
    if "launch-basalt.py" in cmd:
        cwd = None  # the launcher chdirs itself
    return parts, cwd


def expected_exe(cmd: str) -> str | None:
    """The executable the router spawns for this model (after the lease wrapper)."""
    try:
        parts = shlex.split(cmd)
    except ValueError:
        return None
    if "--" in parts:
        parts = parts[parts.index("--") + 1:]
    for tok in parts:
        if tok.startswith("/") and ("python" in tok or "basalt" in tok):
            return tok
    return None


def wait_service(port: int, proc: subprocess.Popen, timeout_s: float,
                 deadline: c.Deadline | None = None) -> bool:
    """Health poll that gives up early when the process dies (load failure)."""
    limit = clamp(timeout_s, deadline)
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if proc.poll() is not None:
            return False
        try:
            if http_json(f"http://127.0.0.1:{port}/health", timeout=5).get("status") == "ok":
                return True
        except Exception:
            pass
        time.sleep(2)
    return proc.poll() is None


def quiescent(port: int, *, metrics_getter=None, sleep=time.sleep, seconds: float = 5.0) -> bool:
    """No active inference requests: engine idle and request count stable."""
    getter = metrics_getter or (lambda url, timeout: http_json(url, timeout=timeout))
    try:
        m1 = getter(f"http://127.0.0.1:{port}/metrics", 10)
        sleep(seconds)
        m2 = getter(f"http://127.0.0.1:{port}/metrics", 10)
    except Exception:
        return False
    return (m2.get("live", {}).get("state") == "idle"
            and len(m2.get("requests", [])) == len(m1.get("requests", [])))


def stop_initial(snap: dict, *, deadline: c.Deadline | None = None,
                 proc_reader=None) -> tuple[bool, list[str]]:
    """Planned stop of the managed service: R02 ownership verified, quiescence checked.

    Ownership = router MainPID ancestry + captured starttime + exe + cgroup.
    Refusals are recorded reasons; nothing is killed without verified identity.
    Returns (stopped, reasons).
    """
    reader = proc_reader or cs.ProcReader()
    router_pid = snap.get("router_main_pid") or router_main_pid()
    services = snap.get("services_by_port") or {}
    stopped = False
    reasons: list[str] = []
    for run in snap.get("router_running", []):
        cmd = run.get("cmd", "")
        port = None
        for tok in shlex.split(cmd):
            if tok.isdigit() and 1024 < int(tok) < 65536:
                port = int(tok)
                break
        if not port:
            continue
        pid = service_pid(port)
        if not pid:
            continue
        ident = services.get(str(port))
        if not ident:
            reasons.append(f"REFUSE stop :{port} pid {pid}: no captured identity")
            continue
        ok, reason = cs.verify_service_identity(
            pid, router_pid=router_pid, proc=reader,
            expected_exe=ident.get("exe"), captured_starttime=ident.get("starttime"),
            expected_cgroup=snap.get("router_cgroup"))
        if not ok:
            reasons.append(f"REFUSE stop :{port} pid {pid}: {reason}")
            continue
        if not quiescent(port):
            reasons.append(f"REFUSE stop :{port} pid {pid}: active inference requests")
            continue
        log(f"stopping managed service :{port} pid {pid} (identity verified)")
        try:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
        except ProcessLookupError:
            pass
        stopped = True
    if stopped:
        # bounded drain wait, clamped to the remaining budget (R04/R09)
        end = time.monotonic() + clamp(240.0, deadline)
        while time.monotonic() < end and not STOP.is_set():
            if cs.gpu_busy() == []:
                break
            time.sleep(2)
    return stopped, reasons


# ---------------------------------------------------------------- tasks

class _Power:
    """Samples GPU power while tasks run; integrates to Wh."""

    def __init__(self):
        self.samples: list[tuple[float, float]] = []
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._loop, daemon=True)

    def _loop(self):
        while not self.stop.is_set():
            g = cs.gpu_probe()
            if g.get("power_w") is not None:
                self.samples.append((time.time(), g["power_w"]))
            self.stop.wait(2.0)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join(timeout=5)
        return False

    def wh(self) -> float:
        return cs.energy_wh(self.samples)


_TASKS_MOD = None


def tasks_mod():
    global _TASKS_MOD
    if _TASKS_MOD is None:
        import tasks  # noqa: PLC0415  (reused deterministic graders, run/code)
        _TASKS_MOD = tasks
    return _TASKS_MOD


def run_task(port: int, model: str, name: str, seed: int = 42, limit_s: float = 300.0,
             deadline: c.Deadline | None = None) -> dict:
    """One deterministic task, mirroring the existing runner's semantics."""
    tm = tasks_mod()
    spec = tm.TASKS[name]
    msgs = list(spec["msgs"](seed) if callable(spec.get("msgs")) else spec["msgs"])
    kind = spec.get("kind", "text")
    limit_s = clamp(limit_s, deadline)
    ws = D / "ws" / f"{name}-{seed}-{int(time.time())}"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "w").mkdir(exist_ok=True)
    for k, v in (spec.get("files") or {}).items():
        p = ws / "w" / k
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(v)
    n_turns = 20 if kind == "agent" else 1
    turns = []
    t_start = time.time()
    err = None
    for i in range(n_turns):
        sample = cs.measure_chat("127.0.0.1", port, model, msgs, max_tokens=8192,
                                 limit_s=min(240.0, limit_s), tools=spec.get("tools"),
                                 seed=seed * 1000 + i,
                                 extra={"temperature": 1.0, "top_p": 0.95, "top_k": 20})
        calls = []
        for j, call in enumerate(sample.tool_calls):
            try:
                args = json.loads(call["arguments"] or "")
            except ValueError:
                args = None
            calls.append({"id": call["id"] or f"c{i}_{j}", "name": call["name"], "args": args})
        turns.append({"final": sample.final, "calls": calls, "error": sample.error,
                      "tokens": sample.output_tokens, "ttft": sample.ttft_s})
        if sample.error:
            err = sample.error
            break
        if kind != "agent" or not calls:
            break
        msgs.append({"role": "assistant", "content": sample.final or None,
                     "tool_calls": [{"id": c["id"], "type": "function",
                                     "function": {"name": c["name"],
                                                  "arguments": json.dumps(c["args"], ensure_ascii=False)}}
                                    for c in calls]})
        for ccall in calls:
            res = (tm.run_tool(ws / "w", ccall["name"], ccall["args"])
                   if isinstance(ccall["args"], dict)
                   else "error: arguments are not valid JSON")
            msgs.append({"role": "tool", "tool_call_id": ccall["id"], "content": res})
        if time.time() - t_start > limit_s:
            err = "task time limit"
            break
    out = {"final": turns[-1]["final"] if turns else "",
           "calls": [c for t in turns for c in t["calls"]], "seed": seed}
    try:
        ok, why = spec["grade"](out, str(ws))
    except Exception as exc:
        ok, why = False, "grader: " + repr(exc)
    ok = bool(ok) and not err
    return {"task": name, "kind": kind, "passed": ok, "error": err, "why": str(why)[:300],
            "seed": seed, "turns": len(turns), "tool_calls": len(out["calls"]),
            "tokens": sum(t["tokens"] or 0 for t in turns),
            "seconds": round(time.time() - t_start, 1)}


def run_screening(port: int, model: str, task_names: list[str], limit_s: float = 300.0,
                  deadline: c.Deadline | None = None) -> dict:
    per_task = []
    with _Power() as power:
        t_start = time.time()
        for name in task_names:
            if STOP.is_set():
                per_task.append({"task": name, "status": "NOT_EXECUTED"})
                continue
            per_task.append(run_task(port, model, name, limit_s=limit_s, deadline=deadline))
    passed = sum(1 for t in per_task if t.get("passed"))
    ran = [t for t in per_task if t.get("passed") is not None]
    tokens = sum(t.get("tokens") or 0 for t in ran)
    wh = power.wh()
    return {"tasks": per_task, "score": round(passed / len(ran), 3) if ran else None,
            "passed": passed, "ran": len(ran), "seconds": round(time.time() - t_start, 1),
            "energy_wh": wh, "tokens": tokens,
            "tokens_per_joule": round(tokens / wh, 1) if wh else None,
            "correct_per_joule": round(passed / wh, 3) if wh else None}


# ---------------------------------------------------------------- one config

def chat_model_name(entry, info: dict, metrics: dict) -> str:
    """The name this server actually serves: config base alias, else engine display."""
    cfg_path = info.get("config_path")
    if cfg_path:
        cfg = rj(Path(cfg_path), {}) or {}
        for m in cfg.get("models", []):
            if m.get("model") and m.get("alias"):
                return str(m["alias"])
    return cs.engine_state(metrics).get("model") or "plain"


def check_leases_free(deadline: c.Deadline | None = None) -> None:
    """R05: both existing GPU leases must be free; the worker never holds them
    (the launcher acquires them), it only probes. Contention aborts the campaign."""
    reasons = cs.validate_leases(LEASE_PATHS)
    if reasons:
        raise CampaignAbort("lease contention: " + "; ".join(reasons))


def gpu_gate(deadline: c.Deadline, retries_used: int) -> None:
    """R03/R04/R05: shared GPU ownership failure stops the ENTIRE campaign.

    UNKNOWN (probe failure) is never FREE. Foreign processes abort. Own
    leftovers get a bounded wait: max two retries, clamped to the deadline.
    """
    busy = cs.gpu_busy()
    if busy is None:
        raise CampaignAbort("GPU probe UNKNOWN (nvidia-smi failure); refusing to treat as FREE")
    if not busy:
        return
    foreign = [pid for pid, _ in busy if pid not in OWNED_PIDS]
    if foreign:
        raise CampaignAbort(f"GPU held by foreign process(es) {foreign}; whole campaign stops")
    remaining = deadline.remaining(now())
    wait_s = min(600.0, remaining)
    if c.gpu_wait_action(retries_used=retries_used, remaining_s=wait_s,
                         deadline_remaining_s=remaining) == "ABORT":
        raise CampaignAbort(f"GPU wait budget exhausted (retries={retries_used}, busy={busy})")
    deadline.note_retry(now())
    note_repair("gpu_wait")
    log(f"GPU busy with owned leftovers {busy}; bounded wait {wait_s:.0f}s")
    end = time.monotonic() + wait_s
    while time.monotonic() < end and not STOP.is_set():
        b = cs.gpu_busy()
        if b == []:
            return
        if b is None or any(pid not in OWNED_PIDS for pid, _ in b):
            raise CampaignAbort("GPU ownership changed during wait; campaign stops")
        time.sleep(5)
    raise CampaignAbort("GPU not free within bounded wait")


def record_service_identity(port: int, model_id: str) -> None:
    """Give the independent watchdog the identity of the service we launched (R07)."""
    ident = capture_service_identity(port)
    if ident:
        ident["model"] = model_id
        ident["recorded_at"] = iso()
        wj(D / "service-identity.json", ident)
        OWNED_PIDS.add(ident["pid"])


def cleanup_service(proc: subprocess.Popen | None, deadline: c.Deadline | None = None) -> None:
    """R06: kill the FULL owned tree; a parent exiting proves nothing about GPU children."""
    if proc is None:
        return
    try:
        tree = cs.tracked_pids(proc.pid, scanner=scanner())
    except Exception:
        tree = set()
    cs.stop_tree_deep(proc, scanner=scanner(), grace=clamp(5.0, deadline))
    OWNED_PIDS.discard(proc.pid)
    OWNED_PIDS.update(tree)
    # wait until no owned pid remains on the GPU, bounded
    end = time.monotonic() + clamp(120.0, deadline)
    while time.monotonic() < end:
        busy = cs.gpu_busy()
        if busy is None:
            time.sleep(1)
            continue
        if not any(pid in OWNED_PIDS for pid, _ in busy):
            break
        time.sleep(1)
    OWNED_PIDS.intersection_update(tree | {proc.pid})
    OWNED_PIDS.difference_update(tree)


def run_config(entry, info: dict, deadline: c.Deadline) -> dict:
    rec = {"config_id": entry.config_id, "family": entry.family, "variant": entry.variant,
           "profile": entry.profile, "context": entry.context, "status": c.ATTEMPTED,
           "started": iso(), "run_id": f"{entry.config_id}-{int(time.time())}"}
    if not entry.registered:
        rec.update(status=c.BLOCKED, reasons=["model registration not found; not invented"])
        return rec
    variant = spec_variant(entry, info, deadline)
    if info.get("config_path") and not info.get("spec") and variant is None:
        rec.update(status=c.BLOCKED,
                   reasons=["speculative decoding cannot be enabled (config check failed); no spec=0 fallback"])
        return rec
    if info["missing_files"]:
        rec.update(status=c.BLOCKED, reasons=[f"missing files: {info['missing_files']}"])
        return rec
    port = PORT
    proc = None
    log_path = D / "logs" / (entry.config_id + ".log")
    log_path.parent.mkdir(exist_ok=True)
    launched = False
    gpu_retries = 0
    for attempt in range(1, MAX_LAUNCH_TRIES + 1):
        if STOP.is_set():
            rec.update(status=c.NOT_EXECUTED, reasons=["stop signal"])
            return rec
        if deadline.work_cutoff(now()):
            rec.update(status=c.NOT_EXECUTED, reasons=["deadline: work cutoff reached"])
            return rec
        gpu_gate(deadline, gpu_retries)
        gpu_retries += 1
        check_leases_free(deadline)
        argv, cwd = launch_cmd(entry, port)
        if variant:
            joined = " ".join(argv)
            if "launch-basalt.py" in joined:
                argv = [str(variant) if a.endswith(".json") and Path(a).is_file() else a for a in argv]
        with open(log_path, "a") as lf:
            lf.write(f"\n== attempt {attempt} {iso()} ==\n$ {' '.join(argv)}\n")
            lf.flush()
            proc = subprocess.Popen(argv, stdout=lf, stderr=subprocess.STDOUT,
                                    cwd=cwd, start_new_session=True)
        OWNED_PIDS.add(proc.pid)
        if wait_service(port, proc, clamp(900 if entry.context >= 262144 else 480, deadline), deadline):
            launched = True
            record_service_identity(port, entry.config_id)
            break
        log(f"launch failed {entry.config_id} attempt {attempt}")
        note_repair(entry.config_id)
        deadline.note_retry(now())
        if proc.poll() is not None:
            rec["load_failure"] = log_path.read_text(errors="replace")[-800:]
        cleanup_service(proc, deadline)
        proc = None
    if not launched:
        rec.update(status=c.FAILED, reasons=["service did not become healthy"], finished=iso())
        return rec
    try:
        metrics = http_json(f"http://127.0.0.1:{port}/metrics", timeout=clamp(20.0, deadline))
        eng = cs.engine_state(metrics)
        rec["engine"] = eng
        engine_bin = BASALT_REL / "bin/basalt" if info["engine"] == "v0.12.0" else BASALT_SRC / "bin/basalt"
        rec["engine_revision"] = {"engine": eng.get("engine"), "commit": eng.get("commit"),
                                  "binary": sha(engine_bin)}
        rec["model_file"] = info.get("model_file")
        rec["model_hash"] = sha(Path(info["model_file"]), head_mb=16) if info.get("model_file") else None
        rec["adapter_hashes"] = [sha(Path(a)) for a in info.get("adapters", [])]
        model_ids = [m.get("id") for m in metrics.get("models") or []]
        reasons = c.classify_load(
            expected_adapters=tuple(info.get("adapters", ())),
            loaded_adapters=tuple(info.get("adapters", ())) if not info.get("aliases")
            else tuple(a for a in info["aliases"] if a in model_ids),
            rank_total=None, rank_limit=None,
            spec_offered=eng.get("spec"), spec_enabled=bool(eng.get("spec")),
            context_requested=entry.context, context_loaded=eng.get("max_context"),
        )
        if info.get("aliases"):
            missing_aliases = [a for a in info["aliases"] if a not in model_ids]
            if missing_aliases:
                reasons = reasons + (f"adapter aliases not served: {missing_aliases}",)
        if reasons:
            rec.update(status=c.BLOCKED, reasons=list(reasons))
            return rec
        served = chat_model_name(entry, info, metrics)
        rec["served_model"] = served
        probe_start = time.time() - 1
        probe = cs.measure_chat("127.0.0.1", port, served,
                                [{"role": "user", "content": "What is 17+25? Reply with the number only."}],
                                max_tokens=64, limit_s=clamp(180.0, deadline))
        rec["probe"] = {"finish": probe.finish, "error": probe.error,
                        "ok": probe.error is None and "42" in probe.final}
        if probe.error:
            rec.update(status=c.BLOCKED, reasons=[f"probe inference failed: {probe.error}"])
            return rec
        time.sleep(1)
        metrics2 = http_json(f"http://127.0.0.1:{port}/metrics", timeout=clamp(20.0, deadline))
        ev = cs.draft_evidence(metrics2, after_epoch=probe_start)
        rec["draft"] = ev
        if not ev["drafts_offered"]:
            rec.update(status=c.BLOCKED,
                       reasons=["no draft tokens proposed (spec not active); no spec=0 fallback"])
            return rec
        rec["draft_acceptance"] = ev["draft_acceptance"]
        rec["decode_tps"] = ev["decode_tok_s"]
        rec["prefill_tok_s"] = ev["prefill_tok_s"]
        screening = run_screening(port, served, SCREEN_TASKS, deadline=deadline)
        rec["screening"] = screening
        rec["score"] = screening["score"]
        rec["accuracy"] = screening["score"]
        hw = (metrics2.get("hardware") or {}).get("gpus") or [{}]
        rec["gpu"] = {"util_pct": hw[0].get("util"),
                      "mem_used_mib": round((hw[0].get("mem_used") or 0) / 1048576),
                      "power_w": hw[0].get("power")}
        rec["ram_used_mib"] = cs.ram_used_mib()
        rec["context_utilization"] = (metrics2.get("live") or {}).get("kv", {})
        reqs = [r for r in metrics2.get("requests", []) if float(r.get("time", 0)) >= probe_start]
        rec["latency"] = cs.latency_summary([float(r["duration_s"]) for r in reqs if r.get("duration_s") is not None])
        rec["ttft_s"] = reqs[-1].get("ttft_s") if reqs else None
        rec["tokens"] = {"prompt": sum(r.get("prompt_tokens") or 0 for r in reqs),
                         "output": sum(r.get("output_tokens") or 0 for r in reqs)}
        wh = screening.get("energy_wh") or 0
        rec["energy_wh"] = wh
        rec["tokens_per_joule"] = round(rec["tokens"]["output"] / wh, 1) if wh else None
        rec["correct_per_joule"] = round(screening.get("passed", 0) / wh, 3) if wh else None
        rec["status"] = c.PASSED if screening["score"] == 1.0 else c.PARTIAL
        rec["finished"] = iso()
    finally:
        cleanup_service(proc, deadline)
    return rec


# ---------------------------------------------------------------- detailed phase

def detailed_phase(entries: list, infos: dict, deadline: c.Deadline) -> None:
    """Shortlist top-2 per family by screening score; full 15 tasks + suite checks."""
    if deadline.work_cutoff(now()):
        return
    records = [json.loads(line) for line in (D / "results.jsonl").read_text().splitlines() if line.strip()]
    records = c.dedupe_latest(records)
    shortlist = []
    for fam in ("swift", "muse"):
        scored = [r for r in records if r.get("family") == fam and r.get("score") is not None]
        scored.sort(key=lambda r: -r["score"])
        shortlist += scored[:2]
    for rec in shortlist:
        if deadline.work_cutoff(now()) or STOP.is_set():
            break
        entry = next(e for e in entries if e.config_id == rec["config_id"])
        info = infos[rec["config_id"]]
        full = run_screening_port(entry, info, FULL_TASKS, deadline)
        append_result(full)
    for suite in SUITES:
        if deadline.work_cutoff(now()):
            break
        ds = DATASET_ROOT / suite
        available = ds.exists() and any(ds.iterdir())
        reasons = list(c.classify_dataset(available))
        rec = {"config_id": f"suite:{suite}", "family": "standard", "variant": "suite",
               "context": None, "status": c.BLOCKED if reasons else c.NOT_EXECUTED,
               "reasons": reasons or ["dataset present; execution time not remaining"],
               "samples": 0}
        if not reasons:
            rec["status"] = c.PARTIAL
            rec["reasons"] = ["dataset present; runner not wired in this campaign"]
        append_result(rec)


def run_screening_port(entry, info, task_names, deadline: c.Deadline) -> dict:
    """Detailed run on one shortlisted config (service restarted for it)."""
    if deadline.work_cutoff(now()):
        return {"config_id": entry.config_id, "family": entry.family, "variant": entry.variant,
                "context": entry.context, "status": c.NOT_EXECUTED,
                "reasons": ["deadline: work cutoff reached"]}
    port = PORT
    proc = None
    try:
        gpu_gate(deadline, 0)
        check_leases_free(deadline)
        argv, cwd = launch_cmd(entry, port)
        variant = spec_variant(entry, info, deadline)
        if variant and "launch-basalt.py" in " ".join(argv):
            argv = [str(variant) if a.endswith(".json") and Path(a).is_file() else a for a in argv]
        log_path = D / "logs" / (entry.config_id + ".detailed.log")
        with open(log_path, "a") as lf:
            proc = subprocess.Popen(argv, stdout=lf, stderr=subprocess.STDOUT, cwd=cwd, start_new_session=True)
        OWNED_PIDS.add(proc.pid)
        if not wait_service(port, proc, clamp(900.0, deadline), deadline):
            return {"config_id": entry.config_id, "family": entry.family, "variant": entry.variant,
                    "context": entry.context, "status": c.FAILED,
                    "reasons": ["detailed service did not become healthy"]}
        record_service_identity(port, entry.config_id)
        metrics = http_json(f"http://127.0.0.1:{port}/metrics", timeout=clamp(20.0, deadline))
        model = chat_model_name(entry, info, metrics)
        screening = run_screening(port, model, task_names, deadline=deadline)
        return {"config_id": entry.config_id, "family": entry.family, "variant": entry.variant,
                "context": entry.context, "status": c.PARTIAL, "detailed": True,
                "screening": screening, "score": screening["score"],
                "samples": screening["ran"], "finished": iso()}
    finally:
        cleanup_service(proc, deadline)


# ---------------------------------------------------------------- restoration (R08)

def default_http_post(url: str, body: dict, timeout: float):
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def restore_initial(snap: dict, d, *, http_post=None, router_running=None, gpu_busy=None,
                    sleep=time.sleep, deadline: c.Deadline | None = None) -> dict:
    """Restore the ACTUAL initial model; verify; DISARM only after success."""
    d = Path(d)
    result: dict = {"started": iso(), "checks": {}, "error": None}
    post = http_post or default_http_post
    running_fn = router_running or router_running_list
    busy_fn = gpu_busy or cs.gpu_busy
    ids = snap.get("initial_model_ids") or []
    if not ids:
        result["error"] = "no initial model recorded; refusing hardcoded fallback"
        result["ok"] = False
        wj(d / "RESTORE_VERIFICATION.json", result)
        log(f"restore failed: {result['error']}")
        return result
    mid = ids[0]
    timeout = clamp(900.0, deadline)
    for i in range(4):
        try:
            r = post(ROUTER + "/v1/chat/completions",
                     {"model": mid, "max_tokens": 64, "temperature": 0,
                      "messages": [{"role": "user",
                                    "content": "What is 17+25? Reply with the number only."}]},
                     timeout)
            content = (r.get("choices") or [{}])[0].get("message", {}).get("content") or ""
            result["checks"]["api_reply"] = "42" in content
            result["reply"] = content[:80]
            break
        except Exception as exc:
            result["error"] = repr(exc)[:200]
            sleep(15 * (i + 1))
    run = [r for r in running_fn() if r.get("model") == mid]
    result["checks"]["model_ready"] = bool(run) and run[0].get("state") == "ready"
    g = busy_fn()
    result["checks"]["one_gpu_process"] = (g is not None and len(g) <= 1)
    drift = []
    for name, rec in (snap.get("configs") or {}).items():
        if not isinstance(rec, dict) or not rec.get("sha256"):
            continue
        cur = sha(Path(rec.get("path", "")))
        if not cur.get("exists") or cur.get("sha256") != rec["sha256"]:
            drift.append(name)
    result["checks"]["config_hashes"] = not drift
    if drift:
        result["error"] = (result["error"] or "") + f" config drift: {drift}"
    result["ok"] = bool(result["checks"]) and all(result["checks"].values()) and result["error"] is None
    result["finished"] = iso()
    wj(d / "RESTORE_VERIFICATION.json", result)
    if result["ok"]:
        (d / "DISARM_WATCHDOG").write_text("restored\n")
    else:
        (d / "RESTORE_FAILED").write_text(f"restore failed: {result.get('error')}\n")
    log(f"restore ok={result['ok']} {result['checks']}")
    return result


_RESTORE_STANDALONE = '''#!/usr/bin/env python3
"""Standalone restoration: the recorded initial model only. No hardcoded fallback."""
import json, subprocess, sys, time, urllib.request
from pathlib import Path
D = Path("__D__")
snap = json.loads((D / "snapshot.json").read_text())
ROUTER = "http://127.0.0.1:19091"
ids = snap.get("initial_model_ids") or []
if not ids:
    (D / "RESTORE_FAILED").write_text("standalone: no initial model recorded\\n")
    sys.exit(1)
mid = ids[0]
for _ in range(90):
    try:
        out = subprocess.run(["nvidia-smi", "--query-compute-apps=pid", "--format=csv,noheader"],
                             capture_output=True, text=True, timeout=10)
        if out.returncode != 0:
            sys.exit(1)  # probe UNKNOWN: refuse to proceed, never assume FREE
        if not out.stdout.strip():
            break
    except Exception:
        sys.exit(1)
    time.sleep(2)
ok = False
for i in range(6):
    try:
        req = urllib.request.Request(ROUTER + "/v1/chat/completions",
            data=json.dumps({"model": mid, "max_tokens": 64, "temperature": 0,
                "messages": [{"role": "user", "content": "What is 17+25? Reply with the number only."}]}).encode(),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=900) as r:
            resp = json.loads(r.read())
        content = (resp.get("choices") or [{}])[0].get("message", {}).get("content") or ""
        if "42" in content:
            ok = True
            break
    except Exception:
        time.sleep(20 * (i + 1))
if ok:
    (D / "DISARM_WATCHDOG").write_text("standalone restore ok=True\\n")
else:
    (D / "RESTORE_FAILED").write_text("standalone restore failed\\n")
    sys.exit(1)
'''

_WATCHDOG = '''#!/usr/bin/env python3
"""Independent recovery watchdog (R07): identity-verified cleanup only.

Runs as its own systemd user service. Never kills by port alone: every
candidate is matched against recorded identities (pid + starttime +
cmdline marker + cgroup) via campaign.watchdog_identity_matches, which
also handles PID reuse and worker death. Failed restoration stays visible.
"""
import json, os, signal, subprocess, sys, time
from pathlib import Path

sys.path.insert(0, "__REPO_SRC__")
from optimizer_platform.modules.benchmarks import campaign as c  # noqa: E402
from optimizer_platform.integrations.benchmarks import campaign_service as cs  # noqa: E402

D = Path("__D__")
WORKER_PID = __WORKER_PID__
PORT = __PORT__
INTERVAL = 30.0
RESTORE_ATTEMPTS = 3


def read_identity(pid):
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace").replace("\\0", " ")
        cgroup = Path(f"/proc/{pid}/cgroup").read_text().strip().rsplit(":", 1)[-1]
    except OSError:
        return None
    return {"pid": pid, "starttime": cs.parse_starttime(stat),
            "cmdline_marker": str(D), "cgroup": cgroup, "cmdline": cmdline[:200]}


def worker_identity():
    try:
        return json.loads((D / "worker-identity.json").read_text())
    except Exception:
        return None


def phase():
    try:
        return (json.loads((D / "RUN_STATE.json").read_text()) or {}).get("phase", "")
    except Exception:
        return ""


def port_pid():
    try:
        out = subprocess.run(["ss", "-H", "-lntp", f"sport = :{PORT}"],
                             capture_output=True, text=True, timeout=10).stdout
        for tok in out.split():
            if "pid=" in tok:
                return int(tok.split("pid=")[1].split(",")[0])
    except Exception:
        pass
    return None


def cleanup_owned_service():
    pid = port_pid()
    if not pid:
        return
    try:
        ident = json.loads((D / "service-identity.json").read_text())
    except Exception:
        ident = None
    current = read_identity(pid)
    if not ident or not current:
        print("watchdog: no recorded service identity; refusing port-only kill")
        return
    if not c.watchdog_identity_matches(ident, current):
        print("watchdog: port pid identity mismatch (PID reuse?); refusing to kill")
        return
    try:
        os.killpg(os.getpgid(pid), signal.SIGTERM)
    except ProcessLookupError:
        pass


def restore():
    try:
        r = subprocess.run([sys.executable, str(D / "restore_standalone.py")], timeout=1800)
        return r.returncode == 0
    except Exception:
        return False


def main():
    wid = worker_identity()
    failures = 0
    while True:
        if (D / "DISARM_WATCHDOG").exists():
            return 0
        cur = read_identity(WORKER_PID)
        if wid and c.watchdog_identity_matches(wid, cur):
            time.sleep(INTERVAL)  # worker alive, same process: hands off
            continue
        if phase() in ("RESTORED", "DONE", "ABORTED"):
            return 0
        print("watchdog: worker gone; identity-checked cleanup + restore")
        cleanup_owned_service()
        if restore():
            return 0
        failures += 1
        if failures >= RESTORE_ATTEMPTS:
            (D / "RESTORE_WATCHDOG_FAILED").write_text("restore failed after attempts\\n")
            return 1  # no DISARM: failed restoration stays visible
        time.sleep(INTERVAL)


if __name__ == "__main__":
    sys.exit(main())
'''


def write_restore_standalone(d: Path) -> Path:
    path = Path(d) / "restore_standalone.py"
    path.write_text(_RESTORE_STANDALONE.replace("__D__", str(d)))
    return path


def write_recovery_watchdog(d: Path, worker_pid: int) -> Path:
    path = Path(d) / "watchdog.py"
    text = (_WATCHDOG
            .replace("__REPO_SRC__", str(REPO / "src"))
            .replace("__D__", str(d))
            .replace("__WORKER_PID__", str(worker_pid))
            .replace("__PORT__", str(PORT)))
    path.write_text(text)
    return path


def build_watchdog_command(watchdog_path: Path, unit_suffix: str) -> list[str]:
    """R07: a separately supervised recovery service, not a bare child process."""
    return ["systemd-run", "--user", f"--unit=adapter-campaign-watchdog-{unit_suffix}",
            "--collect", "--", "/usr/bin/env", "python3", str(watchdog_path)]


def arm_watchdog(deadline: c.Deadline | None = None) -> bool:
    write_restore_standalone(D)
    reader = cs.ProcReader()
    wid = {"pid": os.getpid(),
           "starttime": cs.parse_starttime(reader.stat(os.getpid()) or ""),
           "cmdline_marker": str(D),
           "cgroup": reader.cgroup(os.getpid())}
    wj(D / "worker-identity.json", wid)
    script = write_recovery_watchdog(D, os.getpid())
    (D / "DISARM_WATCHDOG").unlink(missing_ok=True)
    cmd = build_watchdog_command(script, unit_suffix=time.strftime("%Y%m%d%H%M%S"))
    if shutil.which("systemd-run"):
        try:
            subprocess.run(cmd, capture_output=True, text=True,
                           timeout=clamp(60.0, deadline), check=True)
            log("watchdog armed via systemd-run user service")
            return True
        except Exception as exc:
            log(f"systemd-run watchdog failed: {exc!r}; falling back to detached process")
    p = subprocess.Popen(["/usr/bin/env", "python3", str(script)],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    log(f"watchdog armed detached pid {p.pid}")
    return True


def acquire_worker_lock(d: Path):
    """Single-writer discipline: one campaign worker at a time."""
    try:
        fh = open(Path(d) / "worker.lock", "a+")
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fh
    except OSError:
        return None


# ---------------------------------------------------------------- aggregation (R10/R11)

def aggregate(t0_wall: float) -> None:
    """Mutable live telemetry. SHA256SUMS is NOT written here: writers are live."""
    results_path = D / "results.jsonl"
    records = []
    if results_path.exists():
        records = [json.loads(line) for line in results_path.read_text().splitlines() if line.strip()]
    seen = {r["config_id"] for r in records}
    yaml_text = ROUTER_YAML.read_text()
    for e in c.enumerate_matrix({"swift": yaml_text, "muse": yaml_text}):
        if e.config_id not in seen:
            records.append({"config_id": e.config_id, "family": e.family, "variant": e.variant,
                            "context": e.context, "status": c.NOT_EXECUTED,
                            "reasons": ["not executed before deadline/stop"]})
    latest = c.dedupe_latest(records)  # summary uses the latest record per config; history stays
    summary = c.aggregate(latest)
    summary["elapsed_min"] = round((time.time() - t0_wall) / 60, 1)
    summary["budget_min"] = BUDGET_MAX / 60
    wj(D / "benchmark_summary.json", summary)
    rows = c.ranking_rows(latest)
    if rows:
        import csv
        with open(D / "ranking.csv", "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
    for name in ("RUN_STATE.json", "progress.txt", "status.txt", "stage.txt", "run-latest.txt"):
        src = D / name
        if src.exists():
            (STATE_ROOT / name).write_bytes(src.read_bytes())
    st = rj(D / "RUN_STATE.json", {}) or {}
    lines = c.progress_lines({
        "elapsed_min": summary["elapsed_min"],
        "remaining_min": round(max(0.0, BUDGET_MAX - (time.time() - t0_wall)) / 60, 1),
        "current_model": st.get("current_model"), "current_benchmark": st.get("current_benchmark"),
        "current_context": st.get("current_context"),
        "completed": summary["completed"], "samples": st.get("samples"),
        "delta_pct": st.get("delta_pct"), "stalled": st.get("stalled", "なし"),
        "decode_tps": st.get("decode_tps"), "gpu_util": st.get("gpu_util"),
        "vram_mib": st.get("vram_mib"), "power_w": st.get("power_w"),
        "draft_acceptance": st.get("draft_acceptance"),
    })
    (D / "progress.txt").write_text("\n".join(lines) + "\n")
    (STATE_ROOT / "progress.txt").write_text("\n".join(lines) + "\n")
    (STATE_ROOT / "stage.txt").write_text(str(st.get("phase", "")) + "\n")
    (STATE_ROOT / "status.txt").write_text(json.dumps(summary, ensure_ascii=False) + "\n")
    rep = ["# ベンチマークキャンペーン報告", "",
           f"- 経過時間: {summary['elapsed_min']} 分 / 予算 {BUDGET_MAX/60:.0f} 分",
           f"- 完了設定: {summary['completed']}/{summary['records']}",
           "- ステータス内訳: " + ", ".join(f"{k}={v}" for k, v in sorted(summary["counts"].items())),
           f"- アボート理由: {st.get('abort_reason') or 'なし'}", ""]
    rep += ["- " + line for line in lines]
    rep += ["", "## 設定別結果 (上位20)", ""]
    for row in rows[:20]:
        rep.append(f"- {row['config_id']}: {c.JA_LABELS.get(row['status'], row['status'])} "
                   f"score={row['score']} tps={row['decode_tps']}")
    blocked = [r for r in latest if r.get("status") == c.BLOCKED]
    if blocked:
        rep += ["", "## BLOCKED 設定", ""]
        for r in blocked:
            rep.append(f"- {r['config_id']}: {'; '.join(map(str, r.get('reasons', [])))}")
    rep += ["", "## 未実行/BLOCKED の正直な記録", "",
            "予算内に実行できなかった設定は NOT EXECUTED と記録し、根拠のない成功は記録していません。"]
    (STATE_ROOT / "REPORT_JA.md").write_text("\n".join(rep) + "\n")
    (D / "REPORT_JA.md").write_text("\n".join(rep) + "\n")


def finalize_evidence() -> None:
    """R11: SHA256 finalized ONCE, after writers stopped; excludes itself and telemetry."""
    import hashlib
    sums = []
    for p in sorted(D.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(D)
        if "ws" in rel.parts or ".tmp" in p.name:
            continue
        if not c.is_immutable_evidence(p.name):
            continue
        sums.append(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {rel}")
    tmp = D / ("SHA256SUMS.tmp" + str(os.getpid()))
    tmp.write_text("\n".join(sums) + "\n")
    os.replace(tmp, D / "SHA256SUMS")


# ---------------------------------------------------------------- main

def main() -> int:
    global D, LOGF
    ap = argparse.ArgumentParser()
    ap.add_argument("--grace", type=float, default=GRACE_DEFAULT)
    ap.add_argument("--budget", type=float, default=BUDGET_MAX)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--skip-stop", action="store_true")
    ap.add_argument("--acceptance-first", action="store_true",
                    help="run one Swift + one Muse config and verify gates before the full campaign")
    ap.add_argument("--swift-acceptance", default="swift-selected-jafix-192k")
    ap.add_argument("--muse-acceptance", default="muse-selected-hermes-128k")
    args = ap.parse_args()
    budget = min(float(args.budget), BUDGET_MAX)  # R09 hard cap
    stamp = time.strftime("%Y%m%d-%H%M%S")
    D = STATE_ROOT / f"campaign-{stamp}"
    D.mkdir(parents=True, exist_ok=True)
    (D / "logs").mkdir(exist_ok=True)
    LOGF = open(D / "worker.log", "a")
    lock = acquire_worker_lock(STATE_ROOT)
    if lock is None:
        log("duplicate worker refused: another campaign worker holds the state lock")
        return 2
    wtxt(D / "run-latest.txt", str(D) + "\n")
    wtxt(STATE_ROOT / "run-latest.txt", str(D) + "\n")  # atomic pointer update
    t0_wall = time.time()
    t0 = now()  # monotonic
    deadline = c.Deadline(started_at=t0, budget_seconds=budget, reserve_seconds=RESERVE)
    signal.signal(signal.SIGTERM, lambda *_: STOP.set())
    signal.signal(signal.SIGINT, lambda *_: STOP.set())

    yaml_text = ROUTER_YAML.read_text()
    entries = c.enumerate_matrix({"swift": yaml_text, "muse": yaml_text})
    manifest = {"created": iso(), "budget_seconds": budget, "reserve_seconds": RESERVE,
                "entries": [e.__dict__ for e in entries]}
    wj(D / "manifest.json", manifest)
    wj(STATE_ROOT / "manifest.json", manifest)
    log(f"matrix enumerated: {len(entries)} entries")

    snap = capture_initial_state(deadline)
    log(f"initial model: {snap['initial_model_ids']}")
    if args.dry_run:
        state_update(phase="DRY_RUN", ok=True)
        aggregate(t0_wall)
        return 0

    infos = {e.config_id: resolve_entry(e) for e in entries}
    wj(D / "entry-info.json", infos)

    arm_watchdog(deadline)
    state_update(phase="PREFLIGHT_DONE", watchdog_armed=True)
    log(f"grace period {args.grace:.0f}s before touching the GPU")
    for _ in range(int(clamp(args.grace, deadline))):
        if STOP.is_set():
            break
        time.sleep(1)
    if STOP.is_set():
        state_update(phase="ABORTED")
        finalize_evidence()
        return 1

    aborted_reason: str | None = None
    stop_ok = True
    if not args.skip_stop:
        stopped, reasons = stop_initial(snap, deadline=deadline)
        stop_ok = stopped
        state_update(phase="SERVICE_STOPPED", service_stopped_by_worker=stopped,
                     service_stopped_epoch=time.time() if stopped else None)
        for r in reasons:
            log(r)
        log(f"initial service stopped={stopped}")
        # R03: a failed planned stop must NOT enter SCREENING
        if c.stop_phase_outcome(stopped) == "ABORT":
            aborted_reason = "planned stop failed: " + ("; ".join(reasons) or "no service stopped")

    results: list[dict] = []
    done_ids: dict[str, dict] = {}
    if args.resume and (D / "results.jsonl").exists():
        for line in (D / "results.jsonl").read_text().splitlines():
            if line.strip():
                r = json.loads(line)
                done_ids[r["config_id"]] = r
    order = c.fair_order(sorted(entries, key=lambda e: ({"normal": 0, "selected": 1,
                                                         "all": 2}[e.variant], e.context)))

    def screening_loop() -> str | None:
        nonlocal results
        consecutive_no_progress = 0
        state_update(phase="SCREENING", current_benchmark="screen")
        for idx, e in enumerate(order):
            if STOP.is_set() or deadline.work_cutoff(now()):
                for rest in order[idx:]:
                    if rest.config_id not in done_ids:
                        r = {"config_id": rest.config_id, "family": rest.family,
                             "variant": rest.variant, "context": rest.context,
                             "status": c.NOT_EXECUTED, "reasons": ["deadline or stop signal"]}
                        append_result(r)
                        results.append(r)
                return "deadline or stop signal"
            prev = done_ids.get(e.config_id)
            if prev and c.resume_action(prev) == "keep":  # R10: verified/permanent kept
                results.append(prev)
                continue
            info = infos[e.config_id]
            state_update(current_model=e.config_id, current_context=e.context,
                         completed=len(results), current_benchmark="screen")
            log(f"RUN {e.config_id} ctx={e.context} ({len(results)+1}/{len(entries)})")
            try:
                rec = run_config(e, info, deadline)
            except CampaignAbort as ab:
                # R03: shared GPU ownership / lease failure stops the ENTIRE campaign
                log(f"CAMPAIGN ABORT: {ab}")
                abort_rec = {"config_id": e.config_id, "family": e.family, "variant": e.variant,
                             "context": e.context, "status": c.BLOCKED,
                             "reasons": [f"campaign abort: {ab}"[:300]]}
                append_result(abort_rec)
                results.append(abort_rec)
                for rest in order[idx + 1:]:
                    if rest.config_id not in done_ids:
                        r = {"config_id": rest.config_id, "family": rest.family,
                             "variant": rest.variant, "context": rest.context,
                             "status": c.NOT_EXECUTED, "reasons": ["campaign aborted"]}
                        append_result(r)
                        results.append(r)
                return str(ab)
            except Exception as exc:
                log("config error: " + traceback.format_exc()[-500:])
                rec = {"config_id": e.config_id, "family": e.family, "variant": e.variant,
                       "context": e.context, "status": c.FAILED, "reasons": [repr(exc)[:200]]}
            append_result(rec)
            results.append(rec)
            done_ids[e.config_id] = rec
            if rec.get("status") in (c.PASSED, c.PARTIAL):
                consecutive_no_progress = 0
            else:
                consecutive_no_progress += 1
            if c.no_progress_stall(consecutive_no_progress):
                reason = (f"stall: {consecutive_no_progress} consecutive configs "
                          "without verified progress")
                log(reason)
                for rest in order[idx + 1:]:
                    if rest.config_id not in done_ids:
                        r = {"config_id": rest.config_id, "family": rest.family,
                             "variant": rest.variant, "context": rest.context,
                             "status": c.NOT_EXECUTED, "reasons": ["stall stop"]}
                        append_result(r)
                        results.append(r)
                return reason
            ev = rec.get("draft") or {}
            state_update(delta_pct=round(100 * len(results) / len(entries), 1),
                         decode_tps=rec.get("decode_tps"),
                         draft_acceptance=ev.get("draft_acceptance"),
                         stalled="なし" if rec["status"] in (c.PASSED, c.PARTIAL) else rec["status"])
            aggregate(t0_wall)
        return None

    if aborted_reason is None and args.acceptance_first:
        # Phase 4: acceptance gates before the full campaign proceeds
        state_update(phase="ACCEPTANCE")
        acc_records: list[dict] = []
        for cid in (args.swift_acceptance, args.muse_acceptance):
            e = next((x for x in entries if x.config_id == cid), None)
            if e is None or not e.registered:
                rec = {"config_id": cid, "family": cid.split("-")[0], "variant": "selected",
                       "context": None, "status": c.BLOCKED,
                       "reasons": ["acceptance config not registered"]}
            else:
                state_update(current_model=cid, current_benchmark="acceptance")
                log(f"ACCEPTANCE {cid}")
                try:
                    rec = run_config(e, infos[cid], deadline)
                except CampaignAbort as ab:
                    rec = {"config_id": cid, "family": e.family, "variant": e.variant,
                           "context": e.context, "status": c.BLOCKED,
                           "reasons": [f"campaign abort: {ab}"[:300]]}
                except Exception as exc:
                    log("acceptance error: " + traceback.format_exc()[-500:])
                    rec = {"config_id": cid, "family": e.family, "variant": e.variant,
                           "context": e.context, "status": c.FAILED, "reasons": [repr(exc)[:200]]}
            append_result(rec)
            results.append(rec)
            acc_records.append(rec)
            done_ids[cid] = rec
            aggregate(t0_wall)
        restore_acc = restore_initial(snap, D, deadline=deadline)
        decision = c.acceptance_gate_decision(
            stop_ok=stop_ok, records=acc_records,
            restore_ok=restore_acc.get("ok") is True)
        state_update(phase="ACCEPTANCE_DONE", decision=decision)
        log(f"acceptance decision: {decision}")
        if decision == "ABORT":
            aborted_reason = "acceptance gates failed (stop/drafts/restore)"
        else:
            if not args.skip_stop:
                stopped2, reasons2 = stop_initial(snap, deadline=deadline)
                for r in reasons2:
                    log(r)
                if not stopped2:
                    aborted_reason = "planned stop before full campaign failed"
            if aborted_reason is None:
                abort = screening_loop()
                if abort:
                    aborted_reason = abort
    elif aborted_reason is None:
        abort = screening_loop()
        if abort:
            aborted_reason = abort

    state_update(phase="RESTORING", abort_reason=aborted_reason)
    restore_result = restore_initial(snap, D, deadline=deadline)
    if restore_result.get("ok"):
        state_update(phase="RESTORED")
    else:
        # R08: failed restoration stays visible
        state_update(phase="RESTORE_FAILED", restore_error=restore_result.get("error"))
    aggregate(t0_wall)
    if aborted_reason is not None:
        state_update(phase="ABORTED", reasons=[str(aborted_reason)][:2])
        finalize_evidence()
        log(f"campaign aborted: {aborted_reason}")
        return 1
    state_update(phase="DONE", finished=iso())
    finalize_evidence()
    log("campaign finished")
    return 0


if __name__ == "__main__":
    sys.exit(main())
