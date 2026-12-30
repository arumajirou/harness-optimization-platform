#!/usr/bin/env python3
"""Detached benchmark campaign worker (recovery-hardened).

Runs the 76-configuration matrix (Swift/Muse/Nano) without any LLM calls: service control,
speculative-decoding evidence, screening tasks, restoration and reporting.
Supervised by an independently launched systemd user service (watchdog),
never by a bare child process of the worker itself.

Recovery invariants:
  * the served model is rediscovered and verified right before a planned stop;
    if another client changed it, nothing is touched and the campaign aborts
  * a restoration is owed only after a stop was announced, and then always run
  * the watchdog is an independent systemd unit; without it nothing is stopped
  * stop failure or shared GPU/lease ownership failure aborts the WHOLE campaign
  * UNKNOWN probe results are never FREE; launcher leases are observed, and the
    campaign holds its own exclusive lease acquired before the grace period
  * launched processes are tracked by (pid, start time) until they are dead
  * one monotonic deadline (<=36000s, 1800s reserve) bounds the work;
    restoration has its own budget and cannot be starved by an overrun
  * every attempt is an immutable file; resume reuses matching measurements
  * exactly one terminal state in PROGRESS.json; evidence is hashed by the
    watchdog after the worker and all engines have exited

Exit codes: 0 completed, 1 aborted, 2 duplicate worker, 3 restoration failed.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
from collections.abc import Callable
from pathlib import Path

HOME = Path.home()
REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from optimizer_platform.modules.benchmarks import campaign as c  # noqa: E402
from optimizer_platform.integrations.benchmarks import campaign_evidence as ev  # noqa: E402
from optimizer_platform.integrations.benchmarks import campaign_service as cs  # noqa: E402
from optimizer_platform.integrations.benchmarks import campaign_watchdog as wd  # noqa: E402
from optimizer_platform.integrations.benchmarks import service_recovery as sr  # noqa: E402
from optimizer_platform.integrations.benchmarks.host_probe import HostProbe  # noqa: E402
from optimizer_platform.integrations.benchmarks.gpu_lease_fs import GpuLease  # noqa: E402

RUN_CODE = HOME / ".local/state/multi-model-adapter-optimization/run/code"
sys.path.insert(0, str(RUN_CODE))

ROUTER_YAML = HOME / ".local/state/ai-harness-optimization/r06-r09-recovery-b73muuot/llama-swap.192k.yaml"
ROUTER = "http://127.0.0.1:19091"
ROUTER_SERVICE = "opencode-llama-swap.service"
LEASE_PATHS = [
    HOME / ".local/state/loto-harness/leases/gpu_0.lock",
    HOME / ".local/state/dedicated-engine-validation/gpu.lock",
]
# Campaign-level exclusive lease: acquired atomically before the grace period,
# held for the campaign, revalidated before any stop, released at the end.
LEASE_TTL_SECONDS = 3600.0
LEASE: GpuLease | None = None
OPENCODE_JSON = HOME / ".config/opencode/opencode.json"
BASALT_SRC = HOME / ".local/opt/basalt/src"
BASALT_REL = HOME / ".local/opt/basalt/releases/v0.12.0"
DATASET_ROOT = Path("/mnt/e/env/harness/benchmark-runtime/datasets")
STATE_ROOT = HOME / ".local/state/adapter-spec-benchmark"
CONFIG_FILES = {
    "router_yaml": ROUTER_YAML,
    "opencode_json": OPENCODE_JSON,
    "lease_script": HOME / ".local/state/model-launchers/verified-contexts/with-gpu-lease.sh",
    "engine_src_binary": BASALT_SRC / "bin/basalt",
    "engine_rel_binary": BASALT_REL / "bin/basalt",
}

BUDGET_MAX = 36000.0
RESERVE = 1800.0
GRACE_DEFAULT = 480.0
PORT = 19400
STOP_POLICY = sr.StopPolicy()
RESTORE_POLICY = sr.RestorePolicy()
WATCHDOG_MARGIN = 900.0  # beyond budget and restoration before the worker counts as hung
PROTOCOL_VERSION = 1  # raise when run_config/run_task measure something different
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
STATE: dict = {}  # merged telemetry behind RUN_STATE.json and PROGRESS.json
SCANNER = None  # lazy cs.real_proc_scanner()
HOST = None  # lazy HostProbe; tests inject a fake host


class CampaignAbort(Exception):
    """Shared-ownership / lease / budget failure: stops the ENTIRE campaign."""


def scanner():
    global SCANNER
    if SCANNER is None:
        SCANNER = cs.real_proc_scanner()
    return SCANNER


def host():
    global HOST
    if HOST is None:
        HOST = HostProbe(router_url=ROUTER, router_unit=ROUTER_SERVICE, lease_paths=LEASE_PATHS)
    return HOST


def owned() -> wd.OwnedProcesses:
    return wd.OwnedProcesses(D)


def now() -> float:
    """Monotonic clock: the deadline never depends on wall-clock adjustments."""
    return host().monotonic()


def iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def log(msg: str) -> None:
    line = f"{iso()} {msg}"
    print(line, flush=True)
    if LOGF:
        LOGF.write(line + "\n")
        LOGF.flush()


wj = ev.atomic_write_json
wtxt = ev.atomic_write_text


def rj(path: Path, default=None):
    return ev.read_json(path, default)


def append_result(rec: dict) -> dict:
    """The immutable attempt file is the record; results.jsonl is a convenience log."""
    saved = ev.AttemptStore(D).write(rec)
    with open(D / "results.jsonl", "a") as fh:
        fh.write(json.dumps(saved, ensure_ascii=False) + "\n")
    return saved


def state_update(*, terminal: bool = False, **kw) -> None:
    """Publish PROGRESS.json (and the RUN_STATE.json telemetry) atomically."""
    STATE.update(kw)
    fields = {k: v for k, v in STATE.items() if k != "phase"}
    doc = ev.write_progress(D / "PROGRESS.json", phase=STATE.get("phase", "STARTING"),
                            terminal=terminal, campaign=str(D), **fields)
    wj(D / "RUN_STATE.json", doc)
    wd.mirror_progress(str(STATE_ROOT / "PROGRESS.json"), doc, claim=True)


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

def capture_initial_state() -> tuple[sr.Discovery, dict[str, str]]:
    """Verified original service plus the config hashes restoration must still match."""
    found = sr.discover(host())
    hashes = {str(p): host().config_hash(str(p)) for p in CONFIG_FILES.values()}
    wj(D / "snapshot.json", {
        "captured_at": iso(),
        "original": found.service.to_dict() if found.service else None,
        "failures": [str(f) for f in found.failures],
        "router_models": list(found.running_models),
        "router_capabilities": vars(host().router_capabilities()),
        "config_hashes": hashes,
        "gpu": cs.gpu_probe(),
    })
    return found, {p: h for p, h in hashes.items() if h}


def unverifiable(found: sr.Discovery) -> str | None:
    """Why this service could not be restored exactly, so must not be stopped."""
    if found.service is None:
        return found.reason
    if not found.service.context or not found.service.engine_model:
        return (f"original context/model identity unknown (context={found.service.context}, "
                f"engine_model={found.service.engine_model})")
    return None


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


_HASHES: dict[str, dict] = {}


def cached_sha(path: Path, head_mb: int = 0) -> dict:
    key = f"{path}:{head_mb}"
    if key not in _HASHES:
        _HASHES[key] = sha(path, head_mb)
    return _HASHES[key]


def engine_binary(info: dict) -> Path:
    return (BASALT_REL if info["engine"] == "v0.12.0" else BASALT_SRC) / "bin/basalt"


def config_fingerprint(entry, info: dict) -> dict:
    """Everything that changes what a measurement means. Equal means reusable."""
    return {
        "protocol": PROTOCOL_VERSION,
        "cmd": entry.cmd,
        "context": entry.context,
        "config_sha256": info.get("config_sha256"),
        "engine_binary": cached_sha(engine_binary(info)).get("sha256"),
        "model": cached_sha(Path(info["model_file"]), 16) if info.get("model_file") else None,
        "adapters": [cached_sha(Path(a)) for a in info.get("adapters", [])],
        "tasks": SCREEN_TASKS,
        "graders_sha256": cached_sha(RUN_CODE / "tasks.py").get("sha256"),
    }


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


def wait_service(port: int, proc: subprocess.Popen, timeout_s: float,
                 deadline: c.Deadline | None = None) -> bool:
    """Health poll that gives up early when the process dies (load failure)."""
    limit = clamp(timeout_s, deadline)
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if proc.poll() is not None:
            return False
        owned().add_tree(host(), proc.pid)
        try:
            if http_json(f"http://127.0.0.1:{port}/health", timeout=5).get("status") == "ok":
                return True
        except Exception:
            pass
        time.sleep(2)
    return False


def planned_stop(original: sr.ServiceObservation, config_hashes: dict[str, str],
                 deadline: c.Deadline) -> None:
    """Stop the original service, or abort the campaign with the exact reason."""
    policy = sr.StopPolicy(STOP_POLICY.quiet_seconds, clamp(STOP_POLICY.timeout_seconds, deadline),
                           STOP_POLICY.poll_seconds)
    if not wd.is_alive(D, host()):
        raise CampaignAbort("watchdog is not running; refusing to stop the service")
    previous = wd.recovery_state(D)
    report = sr.stop_service(original, host(), policy,
                             on_intent=lambda _target: wd.require_restoration(D, original, config_hashes))
    if not report.acted and wd.recovery_state(D) != previous:
        wd.withdraw_restoration(D, previous)
    number = len(list(D.glob("stop-report-*.json"))) + 1
    wj(D / f"stop-report-{number:02d}.json", report.to_dict())
    state_update(phase="SERVICE_STOPPED" if report.stopped else "STOP_FAILED",
                 stop={"stopped": report.stopped, "acted": report.acted, "method": report.method,
                       "reason": report.reason or None})
    log(f"planned stop stopped={report.stopped} acted={report.acted} {report.reason}")
    if not report.stopped:
        raise CampaignAbort(f"planned stop failed: {report.reason}")


def restore_original() -> dict | None:
    """Pay back an announced stop; ``None`` when nothing was ever stopped."""
    state = wd.recovery_state(D)
    if not state.get("restore_needed") or state.get("restored"):
        return None
    survivors = owned().terminate(host())
    if survivors:
        log(f"owned processes survived SIGKILL: {[p.pid for p in survivors]}")
    result = wd.restore_recorded(D, host(), RESTORE_POLICY, by="worker")
    log(f"restore restored={result['restored']} {result['reason'] or ''}")
    return result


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


def check_leases_free() -> None:
    """Both GPU leases must be free; the launcher acquires them, the worker only looks."""
    held = [s for s in map(host().lease, host().lease_paths) if s.state != "FREE"]
    if held:
        raise CampaignAbort("lease contention: " + "; ".join(
            f"{s.path} {s.state} by {list(s.holders)}" for s in held))


def gpu_gate(deadline: c.Deadline, retries_used: int) -> None:
    """Shared GPU ownership failure stops the ENTIRE campaign.

    UNKNOWN (probe failure) is never FREE. Foreign processes abort. Own
    leftovers get a bounded wait: max two retries, clamped to the deadline.
    """
    def busy_pids() -> list[int]:
        apps = host().gpu_apps()
        if apps is None:
            raise CampaignAbort("GPU probe UNKNOWN (nvidia-smi failure); refusing to treat as FREE")
        mine = {p.pid for p in owned().alive(host())}
        foreign = [pid for pid, _ in apps if pid not in mine]
        if foreign:
            raise CampaignAbort(f"GPU held by foreign process(es) {foreign}; whole campaign stops")
        return [pid for pid, _ in apps]

    busy = busy_pids()
    if not busy:
        return
    remaining = deadline.remaining(now())
    wait_s = min(600.0, remaining)
    if c.gpu_wait_action(retries_used=retries_used, remaining_s=wait_s,
                         deadline_remaining_s=remaining) == "ABORT":
        raise CampaignAbort(f"GPU wait budget exhausted (retries={retries_used}, busy={busy})")
    deadline.note_retry(now())
    note_repair("gpu_wait")
    log(f"GPU busy with owned leftovers {busy}; bounded wait {wait_s:.0f}s")
    end = now() + wait_s
    while now() < end and not STOP.is_set():
        if not busy_pids():
            return
        host().sleep(5)
    raise CampaignAbort("GPU not free within bounded wait")


def cleanup_service(proc: subprocess.Popen | None) -> None:
    """Stop the FULL owned tree; a parent exiting proves nothing about GPU children.

    Whatever survives stays registered, so gpu_gate, restoration and the
    watchdog still know it is ours.
    """
    if proc is None:
        return
    owned().add_tree(host(), proc.pid)
    cs.stop_tree_deep(proc, scanner=scanner())
    survivors = owned().terminate(host())
    if survivors:
        log(f"owned processes still alive: {[p.pid for p in survivors]}")


def run_config(entry, info: dict, deadline: c.Deadline) -> dict:
    rec = {"config_id": entry.config_id, "family": entry.family, "variant": entry.variant,
           "profile": entry.profile, "context": entry.context, "status": c.ATTEMPTED,
           "started": iso(), "run_id": f"{entry.config_id}-{int(time.time())}",
           "fingerprint": config_fingerprint(entry, info)}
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
        check_leases_free()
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
        owned().add_tree(host(), proc.pid)
        if wait_service(port, proc, clamp(900 if entry.context >= 262144 else 480, deadline), deadline):
            launched = True
            break
        log(f"launch failed {entry.config_id} attempt {attempt}")
        note_repair(entry.config_id)
        deadline.note_retry(now())
        if proc.poll() is not None:
            rec["load_failure"] = log_path.read_text(errors="replace")[-800:]
        cleanup_service(proc)
        proc = None
    if not launched:
        rec.update(status=c.FAILED, reasons=["service did not become healthy"], finished=iso())
        return rec
    try:
        metrics = http_json(f"http://127.0.0.1:{port}/metrics", timeout=clamp(20.0, deadline))
        eng = cs.engine_state(metrics)
        rec["engine"] = eng
        rec["engine_revision"] = {"engine": eng.get("engine"), "commit": eng.get("commit"),
                                  "binary": cached_sha(engine_binary(info))}
        rec["model_file"] = info.get("model_file")
        rec["model_hash"] = cached_sha(Path(info["model_file"]), 16) if info.get("model_file") else None
        rec["adapter_hashes"] = [cached_sha(Path(a)) for a in info.get("adapters", [])]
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
        draft = cs.draft_evidence(metrics2, after_epoch=probe_start)
        rec["draft"] = draft
        if not draft["drafts_offered"]:
            rec.update(status=c.BLOCKED,
                       reasons=["no draft tokens proposed (spec not active); no spec=0 fallback"])
            return rec
        rec["draft_acceptance"] = draft["draft_acceptance"]
        rec["decode_tps"] = draft["decode_tok_s"]
        rec["prefill_tok_s"] = draft["prefill_tok_s"]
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
        cleanup_service(proc)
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
        check_leases_free()
        argv, cwd = launch_cmd(entry, port)
        variant = spec_variant(entry, info, deadline)
        if variant and "launch-basalt.py" in " ".join(argv):
            argv = [str(variant) if a.endswith(".json") and Path(a).is_file() else a for a in argv]
        log_path = D / "logs" / (entry.config_id + ".detailed.log")
        with open(log_path, "a") as lf:
            proc = subprocess.Popen(argv, stdout=lf, stderr=subprocess.STDOUT, cwd=cwd, start_new_session=True)
        owned().add_tree(host(), proc.pid)
        if not wait_service(port, proc, clamp(900.0, deadline), deadline):
            return {"config_id": entry.config_id, "family": entry.family, "variant": entry.variant,
                    "context": entry.context, "status": c.FAILED,
                    "reasons": ["detailed service did not become healthy"]}
        metrics = http_json(f"http://127.0.0.1:{port}/metrics", timeout=clamp(20.0, deadline))
        model = chat_model_name(entry, info, metrics)
        screening = run_screening(port, model, task_names, deadline=deadline)
        return {"config_id": entry.config_id, "family": entry.family, "variant": entry.variant,
                "context": entry.context, "status": c.PARTIAL, "detailed": True,
                "screening": screening, "score": screening["score"],
                "samples": screening["ran"], "finished": iso()}
    finally:
        cleanup_service(proc)


# ---------------------------------------------------------------- watchdog

def arm_watchdog(deadline: c.Deadline) -> None:
    """Start the independent watchdog and prove it runs. Raises; there is no fallback."""
    hard = deadline.started_at + deadline.budget_seconds + RESTORE_POLICY.budget_seconds + WATCHDOG_MARGIN
    me = host().process(os.getpid())
    if me is not None:
        wd.write_config(D, wd.WatchdogConfig(
            worker=me, hard_deadline=hard, router_url=ROUTER, router_unit=ROUTER_SERVICE,
            lease_paths=tuple(map(str, LEASE_PATHS)), progress_mirror=str(STATE_ROOT / "PROGRESS.json")))
    identity = wd.arm(D, host(), unit=f"adapter-campaign-watchdog-{D.name}")
    log(f"watchdog armed: {identity}")


def acquire_worker_lock(d: Path):
    """Single-writer discipline: one campaign worker at a time."""
    try:
        fh = open(Path(d) / "worker.lock", "a+")
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fh
    except OSError:
        return None


# ---------------------------------------------------------------- aggregation

def aggregate(t0_wall: float) -> None:
    """Live telemetry derived from the attempts; unexecuted configs are filled in here only."""
    records = ev.AttemptStore(D).read_all()
    seen = {r["config_id"] for r in records}
    yaml_text = ROUTER_YAML.read_text()
    for e in c.enumerate_matrix({"swift": yaml_text, "muse": yaml_text, "nano": yaml_text}):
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
        import io
        buf = io.StringIO(newline="")
        w = csv.DictWriter(buf, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
        wtxt(D / "ranking.csv", buf.getvalue())
    st = rj(D / "RUN_STATE.json", {}) or {}
    wj(STATE_ROOT / "RUN_STATE.json", st)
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
    wtxt(D / "progress.txt", "\n".join(lines) + "\n")
    wtxt(STATE_ROOT / "progress.txt", "\n".join(lines) + "\n")
    wtxt(STATE_ROOT / "stage.txt", str(st.get("phase", "")) + "\n")
    wtxt(STATE_ROOT / "status.txt", json.dumps(summary, ensure_ascii=False) + "\n")
    rep = ["# ベンチマークキャンペーン報告", "",
           f"- 経過時間: {summary['elapsed_min']} 分 / 予算 {BUDGET_MAX/60:.0f} 分",
           f"- 完了設定: {summary['completed']}/{summary['records']}",
           "- ステータス内訳: " + ", ".join(f"{k}={v}" for k, v in sorted(summary["counts"].items())),
           f"- 終了状態: {st.get('phase')} (復元: {st.get('restore') or '対象外'})",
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
    wtxt(STATE_ROOT / "REPORT_JA.md", "\n".join(rep) + "\n")
    wtxt(D / "REPORT_JA.md", "\n".join(rep) + "\n")


# ---------------------------------------------------------------- main

def campaign_stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def load_reusable(sources: list[str], entries: list, infos: dict) -> dict[str, dict]:
    """Valid attempts of earlier campaigns; every rejection is recorded with its reason."""
    dirs = [Path(s).resolve() for s in sources] or sorted(
        p for p in STATE_ROOT.glob("campaign-*") if p != D and (p / "attempts").is_dir())
    records, notes = [], {}
    for d in dirs:
        try:
            records += [{**r, "source_campaign": r.get("reused_from", {}).get("campaign", str(d))}
                        for r in ev.AttemptStore(d).read_all()]
        except ev.EvidenceError as exc:
            notes[str(d)] = str(exc)
    by_id = {e.config_id: e for e in entries}
    reusable, rejected = c.select_reusable(
        [r for r in records if r.get("config_id") in by_id],
        lambda cid: config_fingerprint(by_id[cid], infos[cid]), SCREEN_TASKS)
    wj(D / "resume.json", {"sources": [str(d) for d in dirs], "unreadable_sources": notes,
                           "reused": sorted(reusable), "rejected": rejected})
    return reusable


def adopt(record: dict) -> dict:
    """Carry an earlier measurement into this campaign, pointing at its origin."""
    body = {k: v for k, v in record.items() if k not in ("attempt", "record_sha256", "source_campaign")}
    origin = record.get("reused_from") or {
        "campaign": record["source_campaign"], "attempt": record["attempt"],
        "record_sha256": record["record_sha256"]}
    return append_result({**body, "reused_from": origin})


def attempt_config(entry, info: dict, deadline: c.Deadline) -> dict:
    """Run one configuration and record the attempt, also when the campaign must stop."""
    base = {"config_id": entry.config_id, "family": entry.family, "variant": entry.variant,
            "context": entry.context}
    if not wd.is_alive(D, host()):
        raise CampaignAbort("watchdog is not running; campaign stops")
    try:
        return append_result(run_config(entry, info, deadline))
    except CampaignAbort as ab:
        append_result({**base, "status": c.BLOCKED, "reasons": [f"campaign abort: {ab}"[:300]]})
        raise
    except Exception as exc:
        log("config error: " + traceback.format_exc()[-500:])
        return append_result({**base, "status": c.FAILED, "reasons": [repr(exc)[:200]]})


def screening_loop(order: list, infos: dict, done: dict[str, dict], deadline: c.Deadline,
                   t0_wall: float) -> None:
    """Every configuration without a usable record, once. Raises CampaignAbort to stop."""
    no_progress = 0
    state_update(phase="SCREENING", current_benchmark="screen")
    for e in order:
        if e.config_id in done:
            continue
        if STOP.is_set() or deadline.work_cutoff(now()):
            raise CampaignAbort("deadline or stop signal")
        if LEASE is not None:
            LEASE.renew()  # bounded TTL: refresh while actively working
        state_update(current_model=e.config_id, current_context=e.context)
        log(f"RUN {e.config_id} ctx={e.context} ({len(done) + 1}/{len(order)})")
        rec = done[e.config_id] = attempt_config(e, infos[e.config_id], deadline)
        verified = rec.get("status") in (c.PASSED, c.PARTIAL)
        no_progress = 0 if verified else no_progress + 1
        state_update(completed=len(done), delta_pct=round(100 * len(done) / len(order), 1),
                     decode_tps=rec.get("decode_tps"),
                     draft_acceptance=(rec.get("draft") or {}).get("draft_acceptance"),
                     stalled="なし" if verified else rec["status"])
        aggregate(t0_wall)
        if c.no_progress_stall(no_progress):
            raise CampaignAbort(f"stall: {no_progress} consecutive configs without verified progress")


def acceptance(ids: list[str], by_id: dict, infos: dict, done: dict[str, dict],
               deadline: c.Deadline) -> None:
    """One Swift and one Muse configuration plus a verified restoration, or abort."""
    state_update(phase="ACCEPTANCE")
    records = []
    for cid in ids:
        if cid not in by_id or not by_id[cid].registered:
            raise CampaignAbort(f"acceptance config not registered: {cid}")
        if cid not in done:
            state_update(current_model=cid, current_benchmark="acceptance")
            log(f"ACCEPTANCE {cid}")
            done[cid] = attempt_config(by_id[cid], infos[cid], deadline)
        records.append(done[cid])
    restored = restore_original()
    decision = c.acceptance_gate_decision(
        stop_ok=True, records=records, restore_ok=restored is None or restored["restored"])
    state_update(phase="ACCEPTANCE_DONE", decision=decision)
    log(f"acceptance decision: {decision}")
    if decision == "ABORT":
        raise CampaignAbort("acceptance gates failed (drafts/restore)")


def run_phases(args, entries: list, deadline: c.Deadline, t0_wall: float) -> None:
    """All campaign work. Returning means completed; every other end raises."""
    infos = {e.config_id: resolve_entry(e) for e in entries}
    wj(D / "entry-info.json", infos)
    order = c.fair_order(sorted(entries, key=lambda e: ({"base": 0, "normal": 0, "selected": 1,
                                                         "all": 2}[e.variant], e.context)))
    done: dict[str, dict] = {}
    if args.resume is not None:
        done = {cid: adopt(r) for cid, r in load_reusable(args.resume, entries, infos).items()}
        log(f"resume: {len(done)} attempts reused")
    state_update(completed=len(done), reused=len(done), total=len(entries))

    found, hashes = capture_initial_state()
    log(f"initial service: {found.running_models} {found.reason}")
    if not args.skip_stop and (problem := unverifiable(found)):
        raise CampaignAbort(f"original service cannot be verified: {problem}")
    arm_watchdog(deadline)
    global LEASE
    LEASE = None
    lease = GpuLease(
        STATE_ROOT / "leases" / "campaign-gpu.lock",
        STATE_ROOT / "leases" / "campaign-gpu.json",
        ttl=LEASE_TTL_SECONDS, campaign=D.name,
    )
    lease_result = lease.acquire()
    if not lease_result.acquired:
        raise CampaignAbort(
            f"GPU lease acquisition failed: {lease_result.decision.reason}")
    LEASE = lease
    log(f"GPU lease: {lease_result.decision.action} {lease_result.decision.reason}")
    state_update(phase="GRACE", watchdog_armed=True)
    log(f"grace period {args.grace:.0f}s before touching the GPU")
    end = now() + clamp(args.grace, deadline)
    while now() < end and not STOP.is_set():
        host().sleep(1)
    if STOP.is_set():
        raise CampaignAbort("stop signal during grace period")

    def lease_checked_stop() -> None:
        holder = lease.holder
        if holder is None:
            raise CampaignAbort("GPU lease lost before stop: no recorded holder")
        ok, reason = lease.revalidate_before_stop(holder)
        if not ok:
            raise CampaignAbort(f"GPU lease lost before stop: {reason}")
        planned_stop(found.service, hashes, deadline)  # type: ignore[arg-type]

    stop: Callable[[], None] = (lambda: None) if args.skip_stop else lease_checked_stop
    stop()
    if args.acceptance_first:
        acceptance([args.swift_acceptance, args.muse_acceptance],
                   {e.config_id: e for e in entries}, infos, done, deadline)
        stop()
    screening_loop(order, infos, done, deadline, t0_wall)


def finish(reason: str | None, t0_wall: float, maintenance: bool = False) -> int:
    """Restore if owed, then publish the single terminal state."""
    if wd.recovery_state(D).get("restore_needed"):
        state_update(phase="RESTORING", abort_reason=reason)
    try:
        result = restore_original()
    except Exception as exc:
        log("restore error: " + traceback.format_exc()[-800:])
        result = {"restored": False, "reason": f"restoration crashed: {exc!r}"[:300]}
    if LEASE is not None:
        LEASE.release()  # after restoration: never free the GPU mid-restore
    state = wd.recovery_state(D)
    needed, restored = bool(state.get("restore_needed")), bool(state.get("restored"))
    phase = "MAINTENANCE" if maintenance else ev.terminal_phase(
        completed=reason is None, restore_needed=needed, restored=restored)
    summary = {k: result.get(k) for k in ("restored", "reason", "triggers", "elapsed_seconds")} if result else None
    state_update(terminal=True, phase=phase, abort_reason=reason, finished=iso(),
                 restore=summary or ({"restored": restored} if needed else None))
    aggregate(t0_wall)
    log(f"campaign ended: {phase} {reason or ''}")
    if needed and not restored:
        return 3
    return 0 if reason is None else 1


def main(argv: list[str] | None = None) -> int:
    global D, LOGF
    ap = argparse.ArgumentParser()
    ap.add_argument("--grace", type=float, default=GRACE_DEFAULT)
    ap.add_argument("--budget", type=float, default=BUDGET_MAX)
    ap.add_argument("--resume", nargs="*", metavar="CAMPAIGN_DIR",
                    help="reuse valid attempts of these campaigns (default: all earlier ones)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--skip-stop", action="store_true")
    ap.add_argument("--acceptance-first", action="store_true",
                    help="run one Swift + one Muse config and verify gates before the full campaign")
    ap.add_argument("--swift-acceptance", default="swift-selected-jafix-192k")
    ap.add_argument("--muse-acceptance", default="muse-selected-hermes-128k")
    ap.add_argument("--maintenance", action="store_true",
                    help="explicit maintenance: no benchmark work; restore only if owed")
    args = ap.parse_args(argv)
    budget = min(float(args.budget), BUDGET_MAX)  # hard cap
    STATE_ROOT.mkdir(parents=True, exist_ok=True)
    lock = acquire_worker_lock(STATE_ROOT)
    if lock is None:
        print("duplicate worker refused: another campaign worker holds the state lock", flush=True)
        return 2
    D = STATE_ROOT / f"campaign-{campaign_stamp()}"
    D.mkdir()
    (D / "logs").mkdir()
    LOGF = open(D / "worker.log", "a")
    STATE.clear()
    wtxt(STATE_ROOT / "run-latest.txt", str(D) + "\n")
    t0_wall = time.time()
    deadline = c.Deadline(started_at=now(), budget_seconds=budget, reserve_seconds=RESERVE)
    signal.signal(signal.SIGTERM, lambda *_: STOP.set())
    signal.signal(signal.SIGINT, lambda *_: STOP.set())

    yaml_text = ROUTER_YAML.read_text()
    entries = c.enumerate_matrix({"swift": yaml_text, "muse": yaml_text, "nano": yaml_text})
    manifest = {"created": iso(), "budget_seconds": budget, "reserve_seconds": RESERVE,
                "entries": [e.__dict__ for e in entries]}
    wj(D / "manifest.json", manifest)
    wj(STATE_ROOT / "manifest.json", manifest)
    log(f"matrix enumerated: {len(entries)} entries")
    if args.dry_run:
        state_update(phase="DRY_RUN", terminal=True)
        aggregate(t0_wall)
        code = 0
    elif args.maintenance:
        state_update(phase="MAINTENANCE")
        code = finish(None, t0_wall, maintenance=True)
    else:
        reason: str | None = None
        try:
            run_phases(args, entries, deadline, t0_wall)
        except (CampaignAbort, wd.WatchdogError) as ab:
            reason = str(ab)
        except Exception as exc:
            reason = f"unexpected error: {exc!r}"[:300]
            log(traceback.format_exc()[-2000:])
        code = finish(reason, t0_wall)
    LOGF.close()
    LOGF = None
    if not wd.is_alive(D, host()):
        ev.finalize_evidence(D)  # no watchdog will: this process is the last writer
    lock.close()
    return code


if __name__ == "__main__":
    sys.exit(main())
