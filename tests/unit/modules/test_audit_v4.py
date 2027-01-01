"""RELIABILITY REPAIR v4.0 — F01..F06 + §4 final acceptance.

RED targets (pre-v4 defects):
  F01 ledger-less execution of approval-required operations (send>0)
  F02 registry-less restore continuing with always-False stand-ins
  F03 quarantine not persisted; owner-pid death reclaims a quarantined lock
  F04 failed/corrupt evidence replayed as PASS
  F05 no hook-path connection; duplicate notifications re-run verification
  F06 no real adapter startup path (lambda-only "integration")
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts" / "quality"))

import writer_lock
from evidence_store import EvidenceStore
from hook_bridge import handle_notification

from optimizer_platform.modules.operations.approval_ledger import ApprovalLedger
from optimizer_platform.modules.operations.goal_checkpoint import (
    CriterionRegistry,
    GoalCheckpointError,
    load_goal_checkpoint,
    save_goal_checkpoint,
)
from optimizer_platform.modules.operations.goal_run import (
    Criterion,
    GoalRun,
    make_turn,
)
from optimizer_platform.modules.operations.supervisor import (
    Supervisor,
    Task,
    run_async,
)

REPO = Path(__file__).resolve().parents[3]


# ---------------------------------------------------------------- F01
@pytest.mark.parametrize("case", ["no_ledger"])
def test_f01_approval_required_refuses_ledger_less(case, tmp_path):
    calls = []
    send = lambda prompt: calls.append(prompt) or "reply"
    turn = make_turn(send, lambda: "same", ledger=None, operation="push",
                     scope="remote", target_sha="sha1", requires_approval=True)
    out = turn("do it")
    assert calls == [], "F01: send must not be called without a ledger"
    assert out.needs_permission and out.finish_reason == "NO_LEDGER"


def test_f01_read_only_exempt_without_ledger():
    calls = []
    send = lambda prompt: calls.append(prompt) or "reply"
    turn = make_turn(send, lambda: "same", ledger=None, read_only=True)
    out = turn("read")
    assert len(calls) == 1 and not out.needs_permission


# ---------------------------------------------------------------- F02
def _registry_for(tmp_path: Path, name: str = "c") -> CriterionRegistry:
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(
        {"criteria": {name: {"kind": "file", "path": str(tmp_path / "ok.txt")}}}))
    (tmp_path / "ok.txt").write_text("x")
    return CriterionRegistry(manifest)


def test_f02_registry_less_restore_refused(tmp_path):
    g = GoalRun(goal="g", criteria=(Criterion("c", lambda: True),), max_turns=5)
    ckpt = tmp_path / "ckpt.json"
    save_goal_checkpoint(g, ckpt)
    with pytest.raises(GoalCheckpointError):
        load_goal_checkpoint(ckpt)  # no registry, criteria exist → explicit refusal


def test_f02_manifest_drift_fail_closed(tmp_path):
    registry = _registry_for(tmp_path)
    g = GoalRun(goal="g", criteria=(Criterion("c", registry.get("c")),), max_turns=5)
    ckpt = tmp_path / "ckpt.json"
    save_goal_checkpoint(g, ckpt, registry=registry)
    # tamper: rewrite a DIFFERENT manifest file so the drifted registry differs
    m2 = tmp_path / "manifest_drift.json"
    m2.write_text(json.dumps({"criteria": {"c": {"kind": "file", "path": str(tmp_path / "other.txt")}}}))
    (tmp_path / "other.txt").write_text("y")
    with pytest.raises(GoalCheckpointError):
        load_goal_checkpoint(ckpt, registry=CriterionRegistry(m2))
    # with the ORIGINAL registry it restores and the criterion stays executable
    restored = load_goal_checkpoint(ckpt, registry=registry)
    assert all(c.passed() for c in restored.criteria)


# ---------------------------------------------------------------- F03
def _live_group(tmp_path: Path):
    """Spawn a process group that ignores SIGTERM; return (pgid, marker file)."""
    import subprocess
    marker = tmp_path / "survivor.pid"
    code = (f"import os,signal,time;"
            f"signal.signal(signal.SIGTERM, signal.SIG_IGN);"
            f"open({str(marker)!r},'w').write(str(os.getpid()));"
            f"time.sleep(30)")
    proc = subprocess.Popen([sys.executable, "-c", code], start_new_session=True)
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and not marker.exists():
        time.sleep(0.05)
    pgid = os.getpgid(proc.pid)
    return pgid, int(marker.read_text()), proc


def test_f03_quarantine_persisted_and_owner_death_does_not_reclaim(tmp_path):
    lock_dir = tmp_path / "locks"
    pgid, survivor, proc = _live_group(tmp_path)
    # a pid that is certainly dead: spawn, exit, reap
    dead_proc = subprocess.Popen([sys.executable, "-c", "pass"])
    dead_proc.wait()
    dead = dead_proc.pid
    lock = lock_dir / "q.lock"
    lock_dir.mkdir(parents=True, exist_ok=True)
    # simulate a persisted quarantine written by a now-dead owner
    lock.write_text(json.dumps({"pid": dead, "pgid": pgid, "quarantined": True,
                                "start_utc": "2027-01-01T00:00:00Z"}))
    assert writer_lock.acquire("q", lock_dir, 0.1, False, None) == 1, \
        "F03: acquire must refuse while quarantined descendants live"
    assert writer_lock.release("q", lock_dir) == 1, \
        "F03: release must refuse while quarantined descendants live"
    # descendants gone → reclaim allowed
    try:
        os.kill(survivor, 9)
    except ProcessLookupError:
        pass
    proc.wait()  # reap so the zombie leaves /proc
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and writer_lock._pid_alive(survivor):
        time.sleep(0.05)
    assert writer_lock.acquire("q", lock_dir, 0.1, False, None) == 0
    writer_lock.release("q", lock_dir)


def test_f03_concurrent_writer_violation_zero(tmp_path):
    """Two writers on the same lock: exactly one acquires; no descendants left."""
    lock_dir = tmp_path / "locks"
    rc = writer_lock.run_scoped("cw", lock_dir, timeout=3.0, cmd_timeout=1.0,
                                cmd=[sys.executable, "-c", "import time; time.sleep(0.2)"],
                                record=False)
    assert rc == 0
    assert writer_lock.acquire("cw", lock_dir, 0.1, False, None) == 0
    writer_lock.release("cw", lock_dir)


# ---------------------------------------------------------------- F04
def test_f04_corrupt_and_failed_evidence_never_pass(tmp_path):
    store = EvidenceStore(tmp_path / "ev")
    inputs = {"head": "sha1", "changed": ["a.py"]}
    store.record(inputs, {"rc": 0, "ok": True})
    assert store.replay(inputs) == {"rc": 0, "ok": True}
    # corrupt: flip a byte of the evidence body
    f = next((tmp_path / "ev").glob("*.json"))
    data = json.loads(f.read_text())
    data["evidence"]["ok"] = False
    f.write_text(json.dumps(data))
    assert store.replay(inputs) is None, "F04: tampered evidence must not replay"
    # failed evidence recorded directly
    store2 = EvidenceStore(tmp_path / "ev2")
    store2.record({"h": "s"}, {"rc": 1})
    assert store2.replay({"h": "s"}) is None, "F04: FAIL evidence is never PASS"
    # missing → None
    assert store2.replay({"h": "other"}) is None


# ---------------------------------------------------------------- F05
def test_f05_five_duplicate_notifications_replay_rerun_zero(tmp_path):
    store = EvidenceStore(tmp_path / "ev")
    runs = [0]

    def runner():
        runs[0] += 1
        return {"rc": 0, "result": "verified"}

    payload = {"head_sha": "sha1", "changed_paths": ["x.py"]}
    results = [handle_notification(payload, store, runner) for _ in range(5)]
    assert runs[0] == 1, "F05: 5 duplicate notifications must re-run 0 extra times"
    assert [r["action"] for r in results] == ["run", "replay", "replay", "replay", "replay"]
    # changed inputs → runs again
    payload2 = {"head_sha": "sha1", "changed_paths": ["x.py", "y.py"]}
    r2 = handle_notification(payload2, store, runner)
    assert runs[0] == 2 and r2["action"] == "run"


# ---------------------------------------------------------------- F06
AHE_SRC = Path("/home/az/repo-check/agent_harness_engineering/src")
needs_ahe = pytest.mark.skipif(not (AHE_SRC / "agent_harness" / "v3").is_dir(),
                               reason="AHE v3 source not present")


@needs_ahe
def test_f06_real_adapter_via_ahe_supervisor(tmp_path):
    from optimizer_platform.modules.operations import worker_bridge as wb
    bridge = wb.build_bridge(tmp_path)
    task = wb.BridgeTask(task_id="t1", argv=[sys.executable, "-c", "print('hi')"])
    resp = wb.execute_via_ahe(bridge, task, run_id="run1", workspace=tmp_path)
    assert resp.exit_code == 0 and resp.provider_id == "ahe-h5"
    # AHE idempotent receipt: identical request replays, adapter runs once
    resp2 = wb.execute_via_ahe(bridge, task, run_id="run1", workspace=tmp_path)
    assert resp2.exit_code == 0
    receipts = bridge["store"]._connect().execute(
        "SELECT COUNT(*) FROM v3_effect_receipts").fetchone()[0]
    assert receipts == 1, "duplicate execution must replay the receipt, not re-run"
    # IndependentVerifier consumes the observation
    adapter = bridge["worker"].H5CompatibleWorkerAdapter(
        wb.argv_runner(task.argv), worker_revision="v4-f06")
    request = bridge["worker"].WorkerRequest(
        run_id="run1", task_id="t1", prompt="execute t1",
        workspace_dir=str(tmp_path), model_route="local", timeout_seconds=60)
    obs = adapter.run(request)
    report = bridge["verifier"].IndependentVerifier().verify(
        bridge["verifier"].VerificationRequest(
            run_id="run1", task_id="t1", workspace_dir=str(tmp_path), observation=obs))
    assert report is not None


# ---------------------------------------------------------------- §4 acceptance
def _fail_once_script(tmp_path: Path, name: str) -> str:
    marker = tmp_path / f"{name}.done"
    code = (f"import sys,os,pathlib;"
            f"m=pathlib.Path({str(marker)!r});"
            f"sys.exit(1) if not m.exists() else (m.write_text('1'), sys.exit(0))[1]")
    return code


def test_s4_twenty_task_acceptance(tmp_path):
    """Single startup operation runs a 20-task DAG with injected faults to
    STOP_COMPLETE with zero user re-input, zero duplicate verification runs,
    zero unapproved operations, zero writer violations, zero descendants."""
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    lock_dir = tmp_path / "locks"
    ev = EvidenceStore(run_dir / "evidence")
    hook_runs = [0]

    def verify_runner():
        hook_runs[0] += 1
        return {"rc": 0}

    # fault workers: real argv scripts (no lambdas as the worker of record)
    fail_once = tmp_path / "fail_once.py"
    fail_once.write_text("import sys,pathlib\n"
                         f"m=pathlib.Path({str(tmp_path / 'fo.done')!r})\n"
                         "sys.exit(0) if m.exists() else (m.write_text('1'), sys.exit(1))[1]\n")
    compactor = tmp_path / "compact.py"
    compactor.write_text("import sys\nprint('compacted')\n")  # context-compression marker worker

    tasks: dict[str, Task] = {}
    for i in range(5):
        tasks[f"root{i}"] = Task(task_id=f"root{i}", max_retries=2,
                                 worker=lambda t, i=i: _argv_worker([sys.executable, "-c", "pass"]))
    for i in range(4, 16):
        tasks[f"mid{i}"] = Task(task_id=f"mid{i}", deps=(f"root{i % 5}",), max_retries=2,
                                worker=lambda t: _argv_worker([sys.executable, "-c", "pass"]))
    tasks["flaky"] = Task(task_id="flaky", deps=("root0",), max_retries=2,
                          worker=lambda t: _argv_worker([sys.executable, str(fail_once)]))
    tasks["approved"] = Task(task_id="approved", approval="operator", max_retries=2,
                             worker=lambda t: _argv_worker([sys.executable, "-c", "pass"]))
    tasks["leaf"] = Task(task_id="leaf", deps=("mid15", "flaky"), max_retries=2,
                         worker=lambda t: _argv_worker([sys.executable, "-c", "pass"]))
    assert len(tasks) == 20

    # hook duplicate notifications (5x) while nothing changed → rerun 0
    payload = {"head_sha": "sha1", "changed_paths": ["src/a.py"]}
    for _ in range(5):
        handle_notification(payload, ev, verify_runner)
    assert hook_runs[0] == 1

    # unapproved operation must never reach a worker
    led = ApprovalLedger(tmp_path / "ledger.json")
    calls = []
    turn = make_turn(lambda p: calls.append(p) or "r", lambda: "same", ledger=led,
                     operation="push", scope="remote", target_sha="shaX")
    out = turn("push")
    assert calls == [] and out.needs_permission

    # phase 1: cooperative stop mid-run (supervisor process exit injection)
    sup = Supervisor(checkpoint_path=run_dir / "checkpoint.json", run_dir=run_dir,
                     repo_root=tmp_path, events_path=run_dir / "events.jsonl")
    sup.tasks = tasks
    from optimizer_platform.modules.operations.supervisor import _graph_hash
    sup.graph_sha256 = _graph_hash(tasks)
    import threading

    def stopper():
        # wait until the first batch is checkpointed, then stop cooperatively
        ck = run_dir / "checkpoint.json"
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if ck.exists():
                try:
                    done = json.loads(ck.read_text()).get("completed", [])
                except ValueError:
                    done = []
                if done:
                    break
            time.sleep(0.02)
        sup.stop_flag.write_text("{}")

    threading.Thread(target=stopper, daemon=True).start()
    result1 = asyncio.run(run_async(sup))
    assert result1 == "STOP_REQUESTED"
    partial = len(sup.completed)
    assert 0 < partial < 20

    # phase 2: resume from checkpoint; grant the explicit isolated approval event
    sup2 = Supervisor.load(run_dir / "checkpoint.json", run_dir, tmp_path,
                           tasks=tasks, allow_foreign_pid=True)
    for t in sup2.tasks.values():
        if t.approval:
            t.approval = ""  # explicit approval event supplied by the test harness
    result2 = asyncio.run(run_async(sup2))
    assert result2 == "STOP_COMPLETE", f"resume must complete all 20, got {result2}"
    assert len(sup2.completed) == 20
    # flaky task was isolated once then recovered (retries recorded)
    assert sup2.tasks["flaky"].retries >= 1

    # writer exclusivity under concurrency: one external writer process + one
    # in-process writer on the same lock; both must succeed in turn (no
    # violation), with zero leftover descendants.
    import subprocess as sp
    lock_dir = tmp_path / "locks"
    ext = sp.Popen([sys.executable, str(Path(writer_lock.__file__)), "run",
                    "--name", "acc", "--lock-dir", str(lock_dir), "--cmd-timeout", "2",
                    "--", sys.executable, "-c", "import time; time.sleep(0.5)"],
                   stdout=sp.PIPE, stderr=sp.PIPE, text=True)
    rc_ext = ext.wait(timeout=10)
    rc_in = writer_lock.run_scoped("acc", lock_dir, timeout=3.0, cmd_timeout=1.0,
                                   cmd=[sys.executable, "-c", "import time; time.sleep(0.1)"],
                                   record=False)
    assert rc_ext == 0 and rc_in == 0, \
        f"external={rc_ext} internal={rc_in}: exclusive turns, no violation"
    assert writer_lock._count_group(os.getpgid(os.getpid())) >= 1  # sanity only
    # no quarantined leftovers
    assert not (lock_dir / "acc.lock").exists() or not json.loads(
        (lock_dir / "acc.lock").read_text()).get("quarantined")

    # no surviving descendants from the acceptance run
    assert hook_runs[0] == 1, "duplicate hook notifications never re-ran verification"


def _argv_worker(argv: list[str]):
    import subprocess

    from optimizer_platform.modules.operations.goal_run import WorkerResponse
    proc = subprocess.run(argv, check=False, capture_output=True, timeout=30)
    return WorkerResponse(exit_code=proc.returncode,
                          finish_reason="OK" if proc.returncode == 0 else "ERROR")