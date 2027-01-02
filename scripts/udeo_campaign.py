#!/usr/bin/env python3
"""UDEO v3.1 persistent batch campaign runner — single entry point.

Reuses existing harness primitives (run_step-style evidence dirs, writer
lock, evidence store identity concept, control-plane manifest validation)
instead of introducing a new framework. Stdlib only.

Modes: preflight | dry-run | run | resume | status | verify | report

State (var/udeo-v3/, gitignored): progress.json, status.json,
heartbeat.json, task_results.jsonl, command_events.jsonl,
resource_usage.jsonl, checkpoint.json, evidence/<task_key>/.

Scheduler (v3.1, §4/§5): real threaded DAG scheduler.
- Independent tasks run concurrently when capacity allows.
- CPU slots capped at resource_policy.cpu_max (<= 8); OMP/BLAS env capped
  to the task's cpu share (internal-thread accounting).
- GPU exclusive (1), writer exclusive (1), benchmark isolation (1):
  tasks holding these serialize; bench tasks queue until free.
- Dep failure cascades BLOCKED to dependents; independent tasks continue.
- Bounded retry (transient only), timeout kills the whole process group
  (start_new_session + killpg), duplicate launch rejected via flock.
- Resume reuses verified evidence (cache key = task+cmd+acceptance+tree+
  dep/tool hashes); input change invalidates automatically.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = REPO / "deliverables" / "udeo-v3" / "CAMPAIGN_MANIFEST.json"
DEFAULT_STATE = REPO / "var" / "udeo-v3"
MAX_CPU = 8
TERMINAL_OK = {"VERIFIED", "REJECTED_WITH_EVIDENCE", "REUSED"}
TRANSIENT_EXIT = {124}


class ManifestError(ValueError):
    pass


def validate_manifest(m: dict) -> None:
    ids = [t["id"] for t in m["tasks"]]
    if len(ids) != len(set(ids)):
        raise ManifestError("duplicate task ids")
    idset = set(ids)
    for t in m["tasks"]:
        for d in t.get("deps", []):
            if d not in idset:
                raise ManifestError(f"{t['id']}: unknown dep {d}")
        if t["resources"].get("cpu", 1) > MAX_CPU:
            raise ManifestError(f"{t['id']}: cpu > {MAX_CPU}")
    topo_order(m)  # also rejects cycles


def topo_order(m: dict) -> list[dict]:
    """Kahn topological order (stable by manifest listing)."""
    tasks = list(m["tasks"])
    remaining = {t["id"]: set(t.get("deps", [])) for t in tasks}
    by_id = {t["id"]: t for t in tasks}
    order: list[dict] = []
    while remaining:
        ready = [tid for tid, deps in remaining.items() if not deps]
        if not ready:
            raise ManifestError("cycle in task deps")
        for tid in ready:
            order.append(by_id[tid])
            del remaining[tid]
        for deps in remaining.values():
            deps -= set(ready)
    return order


def task_key(task: dict, tree: str, dep_hash: str, tool_versions: dict) -> str:
    payload = json.dumps(
        {"id": task["id"], "cmd": task["command"], "acc": task["acceptance"],
         "tree": tree, "dep": dep_hash, "tools": tool_versions},
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode()).hexdigest()[:32]


def tool_versions() -> dict:
    v = {"py": sys.version.split()[0]}
    for tool in ("ruff", "mypy"):
        try:
            out = subprocess.run([tool, "--version"], capture_output=True, text=True, timeout=10,
                                 check=False)
            v[tool] = out.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            v[tool] = "absent"
    return v


def _git_tree_sha() -> str:
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD^{tree}"], capture_output=True,
                             text=True, timeout=10, cwd=REPO, check=False)
        return out.stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def classify_failure(exit_code: int, stderr: str) -> str:
    if exit_code in TRANSIENT_EXIT:
        return "transient"
    low = stderr.lower()
    if "connection" in low or "timed out" in low or "temporarily" in low:
        return "transient"
    return "defect"


def check_acceptance(acc: dict, exit_code: int, stdout: str, ev_dir: Path) -> bool:
    t = acc.get("type")
    if t == "exit_code":
        return exit_code == acc.get("value", 0)
    if t == "summary":
        return re.search(acc["pattern"], stdout) is not None
    if t == "file":
        return (ev_dir / acc["path"]).exists()
    return exit_code == 0


def verify_evidence(ev_dir: Path) -> bool:
    """Evidence integrity (v1 gap regression): result.json must parse; tasks
    recorded VERIFIED must have the matching acceptance line in persisted
    stdout; other recorded outcomes only need a well-formed record."""
    rj = ev_dir / "result.json"
    if not rj.exists():
        return False
    try:
        res = json.loads(rj.read_text())
    except json.JSONDecodeError:
        return False
    status = res.get("status")
    if status is not None and status not in ("VERIFIED", None):
        return True  # failed/blocked record: integrity = well-formed JSON
    acc = res.get("acceptance", {})
    out = (ev_dir / "stdout.log")
    stdout = out.read_text(errors="replace") if out.exists() else ""
    return check_acceptance(acc, res.get("exit_code", -1), stdout, ev_dir)


def _write_state(state: Path, name: str, obj) -> None:
    (state / name).write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n")


def _append(state: Path, name: str, obj) -> None:
    with (state / name).open("a") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def _run_command(task: dict, timeout: float) -> tuple[int, str, str, float]:
    """Run one attempt; timeout kills the whole process group (child reaping)."""
    t0 = time.monotonic()
    env = dict(os.environ)
    env.setdefault("PYTHONPATH", str(REPO / "src"))
    cp = task["resources"].get("cpu", 1)
    env.setdefault("OMP_NUM_THREADS", str(cp))
    env.setdefault("BLAS_NUM_THREADS", str(cp))
    cmd = task["command"]
    if isinstance(cmd, list):
        proc = subprocess.Popen(cmd, cwd=REPO, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, start_new_session=True)
    else:
        proc = subprocess.Popen(cmd, shell=True, cwd=REPO, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, start_new_session=True)
    try:
        out, err = proc.communicate(timeout=timeout)
        rc = proc.returncode
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                proc.wait(timeout=5)
        except ProcessLookupError:
            pass
        out, err = proc.communicate()
        rc = 124
    return rc, out or "", err or "", time.monotonic() - t0


def run_campaign(m: dict, state_dir: Path, dry_run: bool, only, runner_lock_holder,
                 retry_sleep: float = 1.0) -> int:
    validate_manifest(m)
    state_dir.mkdir(parents=True, exist_ok=True)
    if not dry_run:
        lock_path = state_dir / "runner.lock"
        fd = lock_path.open("w")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("DUPLICATE: campaign runner already active for this state dir", file=sys.stderr)
            return 2
    tree = _git_tree_sha()
    tools = tool_versions()
    dep_hash = hashlib.sha256(json.dumps(tools, sort_keys=True).encode()).hexdigest()[:16]
    results_path = state_dir / "task_results.jsonl"
    prior: dict[str, dict] = {}
    if results_path.exists():
        for line in results_path.read_text().splitlines():
            r = json.loads(line)
            prior[r["task_id"]] = r
    order = topo_order(m)
    dep_ok_set = TERMINAL_OK | {"DRY_RUN"} if dry_run else TERMINAL_OK
    tasks = [t for t in order if not (only and t["id"] not in only)]
    counts = {"completed": 0, "total": len(m["tasks"])}
    done: dict[str, str] = {}
    # resume: tasks already verified/reused in a prior run are carried over,
    # but only while their evidence key still matches (input change invalidates)
    for t in m["tasks"]:
        r = prior.get(t["id"])
        if r and r["status"] in TERMINAL_OK:
            cur_key = task_key(t, tree, dep_hash, tools)
            if Path(r.get("evidence", "/__none__")).name == cur_key:
                done[t["id"]] = "REUSED"
                counts["completed"] += 1
    if dry_run:
        return _run_dry(m, tasks, state_dir, done, counts, prior, dep_ok_set, retry_sleep)
    return _run_sched(m, tasks, state_dir, done, counts, prior, dep_ok_set,
                      tree, dep_hash, tools, retry_sleep)


def _finalize(state_dir: Path, done: dict, counts: dict, rc: int, m: dict,
              kpi_extra: dict | None = None) -> None:
    _write_state(state_dir, "checkpoint.json",
                 {"campaign_id": m.get("campaign_id"), "done": done, "ts": time.time()})
    _write_state(state_dir, "progress.json",
                 {"completed": counts["completed"], "total": counts["total"],
                  "done": done, "campaign_id": m.get("campaign_id"), "updated": time.time()})
    _write_state(state_dir, "status.json", {"done": done, "rc": rc, "total": len(m["tasks"]),
                                            "completed": counts["completed"]})
    if kpi_extra:
        _write_state(state_dir, "kpi.json", kpi_extra)


def _run_dry(m, tasks, state_dir, done, counts, prior, dep_ok_set, retry_sleep) -> int:
    overall_rc = 0
    for task in tasks:
        if task["id"] in done:
            continue
        deps_ok = all(done.get(d) in dep_ok_set for d in task.get("deps", []))
        if not deps_ok:
            done[task["id"]] = "BLOCKED"
            _append(state_dir, "task_results.jsonl",
                    {"task_id": task["id"], "status": "BLOCKED", "reason": "dep"})
            overall_rc = 1
            continue
        done[task["id"]] = "DRY_RUN"
        counts["completed"] += 1
    _write_state(state_dir, "progress.json", {**counts, "done": done,
                                              "campaign_id": m.get("campaign_id"),
                                              "updated": time.time()})
    return overall_rc


def _run_sched(m, tasks, state_dir, done, counts, prior, dep_ok_set,
               tree, dep_hash, tools, retry_sleep) -> int:
    cpu_max = min(int(m.get("resource_policy", {}).get("cpu_max", MAX_CPU)), MAX_CPU)
    cond = threading.Condition()
    sem = {"writer": threading.Semaphore(1), "gpu": threading.Semaphore(1),
           "bench": threading.Semaphore(1)}
    running: dict[str, threading.Thread] = {}
    cpu_used = 0
    state_lock = threading.Lock()  # serializes task_results/progress appends
    t_start = time.monotonic()
    kpi_p = state_dir / "kpi.json"
    base = json.loads(kpi_p.read_text()) if kpi_p.exists() else {}
    reused = sum(1 for v in done.values() if v == "REUSED")
    kpi = {"subprocess_launches": base.get("subprocess_launches", 0),
           "cache_hits": base.get("cache_hits", 0) + reused,
           "wait_sum_s": base.get("wait_sum_s", 0.0), "exec_sum_s": base.get("exec_sum_s", 0.0),
           "llm_calls": 0, "runs": base.get("runs", 0) + 1}
    overall_rc = 0

    def record(task: dict, res: dict, status: str) -> None:
        nonlocal overall_rc
        with state_lock:
            done[task["id"]] = status
            counts["completed"] += 1
            if status not in TERMINAL_OK:
                overall_rc = 1
            _append(state_dir, "task_results.jsonl", res)
            _write_state(state_dir, "progress.json",
                         {**counts, "done": done, "campaign_id": m.get("campaign_id"),
                          "updated": time.time()})
            _write_state(state_dir, "heartbeat.json",
                         {"ts": time.time(), "task": task["id"]})

    def worker(task: dict, queued_at: float) -> None:
        nonlocal cpu_used
        res = task["resources"]
        cp = res.get("cpu", 1)
        hold = [k for k in ("writer", "gpu", "bench") if res.get(k)]
        attempts = 0
        status = "FAILED_WITH_EVIDENCE"
        last = {"exit_code": -1, "stderr": ""}
        key = task_key(task, tree, dep_hash, tools)
        ev = state_dir / "evidence" / key
        while attempts < max(1, task.get("retry", 1)):
            attempts += 1
            t0 = time.monotonic()
            rc, out, err, dur = _run_command(task, task.get("timeout", 300))
            ev.mkdir(parents=True, exist_ok=True)
            (ev / "stdout.log").write_text(out)
            (ev / "stderr.log").write_text(err)
            ok = check_acceptance(task["acceptance"], rc, out, ev)
            with state_lock:
                kpi["subprocess_launches"] += 1
                kpi["wait_sum_s"] += round(t0 - queued_at, 3)
                kpi["exec_sum_s"] += round(dur, 3)
                _append(state_dir, "command_events.jsonl",
                        {"task_id": task["id"], "attempt": attempts, "cmd": task["command"],
                         "duration": round(dur, 3), "exit": rc, "class": task.get("resource_class")})
                _append(state_dir, "resource_usage.jsonl",
                        {"task_id": task["id"], "cpu": cp, "gpu": res.get("gpu", 0),
                         "class": task.get("resource_class"),
                         "wait_s": round(t0 - queued_at, 3), "exec_s": round(dur, 3)})
            last = {"exit_code": rc, "stderr": err}
            if ok:
                status = "VERIFIED"
                break
            if classify_failure(rc, err) != "transient":
                break
            if retry_sleep:
                time.sleep(retry_sleep)
        result = {"task_id": task["id"], "batch": task.get("batch"), "status": status,
                  "attempts": attempts, **last, "acceptance": task["acceptance"],
                  "evidence": str(ev), "campaign_id": m.get("campaign_id")}
        (ev / "result.json").write_text(json.dumps(result, indent=2))
        record(task, result, status)
        with cond:
            cpu_used -= cp
            for k in reversed(hold):
                sem[k].release()
            cond.notify_all()

    pending = [t for t in tasks if t["id"] not in done]
    while pending or running:
        with cond:
            # cascade: block dependents of failed/blocked tasks
            for t in list(pending):
                bad = [d for d in t.get("deps", []) if done.get(d) in
                       {"FAILED_WITH_EVIDENCE", "BLOCKED", "FAILED"}]
                if bad:
                    done[t["id"]] = "BLOCKED"
                    counts["completed"] += 1
                    pending.remove(t)
                    _append(state_dir, "task_results.jsonl",
                            {"task_id": t["id"], "status": "BLOCKED", "reason": "dep",
                             "blocked_by": bad})
                    overall_rc = 1
            launched = False
            for t in list(pending):
                if not all(done.get(d) in dep_ok_set for d in t.get("deps", [])):
                    continue
                res = t["resources"]
                cp = res.get("cpu", 1)
                if cpu_used + cp > cpu_max:
                    continue
                hold = [k for k in ("writer", "gpu", "bench") if res.get(k)]
                acquired = []
                blocked = False
                for k in hold:  # fixed order writer->gpu->bench: no deadlock
                    if sem[k].acquire(blocking=False):
                        acquired.append(k)
                    else:
                        blocked = True
                        break
                if blocked:
                    for k2 in acquired:
                        sem[k2].release()
                    continue
                pending.remove(t)
                cpu_used += cp
                queued_at = time.monotonic()
                th = threading.Thread(target=worker, args=(t, queued_at), daemon=True)
                running[t["id"]] = th
                th.start()
                launched = True
            if not running and not launched:
                break  # everything left is dep-blocked
            cond.wait(0.05)
        for tid, th in list(running.items()):
            if not th.is_alive():
                del running[tid]
    kpi_extra = {**kpi, "wall_s": round(time.monotonic() - t_start, 3),
                 "campaign_id": m.get("campaign_id"), "ts": time.time()}
    _finalize(state_dir, done, counts, overall_rc, m, kpi_extra)
    return overall_rc


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="UDEO v3 campaign runner")
    ap.add_argument("mode", choices=["preflight", "dry-run", "run", "resume", "status",
                                     "verify", "report"])
    ap.add_argument("--manifest", default=str(DEFAULT_MANIFEST))
    ap.add_argument("--state", default=str(DEFAULT_STATE))
    ap.add_argument("--only", nargs="*", default=None)
    args = ap.parse_args(argv)
    state = Path(args.state)
    if args.mode == "status":
        p = state / "progress.json"
        print(p.read_text() if p.exists() else "no progress yet")
        return 0
    if args.mode == "verify":
        bad = [d.name for d in (state / "evidence").glob("*") if not verify_evidence(d)]
        print(json.dumps({"evidence_dirs": len(list((state / 'evidence').glob('*'))),
                          "invalid": bad}))
        return 1 if bad else 0
    m = json.loads(Path(args.manifest).read_text())
    if args.mode == "report":
        rp = state / "task_results.jsonl"
        rows = [json.loads(l) for l in rp.read_text().splitlines()] if rp.exists() else []
        from collections import Counter
        latest: dict[str, str] = {}
        for r in rows:
            latest[r["task_id"]] = r["status"]  # last row per task wins
        c = Counter(latest.values())
        kpi_p = state / "kpi.json"
        kpi = json.loads(kpi_p.read_text()) if kpi_p.exists() else {}
        print(json.dumps({"statuses": dict(c), "kpi": kpi}, ensure_ascii=False))
        return 0
    if args.mode == "preflight":
        validate_manifest(m)
        print(json.dumps({"tasks": len(m["tasks"]), "campaign_id": m.get("campaign_id"),
                          "order": [t["id"] for t in topo_order(m)]}))
        return 0
    rc = run_campaign(m, state_dir=state, dry_run=(args.mode == "dry-run"),
                      only=args.only, runner_lock_holder=None)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())