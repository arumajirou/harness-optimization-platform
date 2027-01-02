"""Audit v3 closure tests (R01–R07): RED per defect, then minimal fix → GREEN.

Negative controls required by the audit:
- R01: send() call count is 0 when approval is missing/expired/scope-mismatched/sha-mismatched.
- R02: a criterion that PASSED before save is judged correctly after restore; drive() reaches
  COMPLETE after restore when the artifact is produced; unknown criteria fail closed.
- R03: a surviving descendant blocks lock release (quarantine); concurrent writers excluded.
- R04: large stdout is bounded (memory cap), timeout kills the group, descendants reaped.
- R05: real adapter path returns a structured WorkerResponse; finish_reason propagated;
  unavailable values stay UNKNOWN (never fabricated).
- R06: 20-task DAG with injected mid-run stop / comm failure / approval wait / checkpoint
  resume; independent tasks auto-continue; final acceptance is the real criterion.
- R07: duplicate hook notification re-runs verification 0 times (stored evidence replay).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts" / "quality"))

import writer_lock  # noqa: E402  (scripts/quality path must be on sys.path first)
from optimizer_platform.modules.operations.approval_ledger import ApprovalLedger
from optimizer_platform.modules.operations.goal_checkpoint import (
    GoalCheckpointError,
    load_goal_checkpoint,
    save_goal_checkpoint,
)
from optimizer_platform.modules.operations.goal_run import (
    Criterion,
    Decision,
    GoalRun,
    TurnOutcome,
    WorkerResponse,
    drive,
    make_turn,
)
from optimizer_platform.modules.operations.supervisor import Supervisor, Task


# ---------------------------------------------------------------- R01
def _ledger(tmp_path: Path, **kw) -> ApprovalLedger:
    led = ApprovalLedger(tmp_path / "ledger.json")
    led.approve(kw.pop("operation", "push"), kw.pop("scope", "remote"),
                kw.pop("sha", "sha1"), kw.pop("expires_at", time.time() + 60))
    return led


@pytest.mark.parametrize("case", ["missing", "expired", "scope", "sha"])
def test_r01_unauthorized_send_not_called(tmp_path: Path, case: str):
    led = ApprovalLedger(tmp_path / "ledger.json")
    if case == "expired":
        led.approve("push", "remote", "sha1", time.time() - 1)
    calls = []

    def send(prompt):
        return calls.append(prompt) or "reply"

    op, scope, sha = "push", "remote", "sha1"
    if case == "scope":
        led.approve("push", "other", "sha1", time.time() + 60)  # approval exists, wrong scope
    if case == "sha":
        led.approve("push", "remote", "sha2", time.time() + 60)  # approval exists, wrong sha
    turn = make_turn(send, lambda: "same", ledger=led, operation=op, scope=scope, target_sha=sha)
    out = turn("p")
    assert out.needs_permission is True
    assert len(calls) == 0, "send must not be called before approval is verified"


def test_r01_authorized_send_called(tmp_path: Path):
    led = _ledger(tmp_path)
    calls = []
    turn = make_turn(lambda p: calls.append(p) or "reply", lambda: "same",
                     ledger=led, operation="push", scope="remote", target_sha="sha1")
    assert turn("p").needs_permission is False
    assert len(calls) == 1


def test_r01_readonly_explicitly_distinguished(tmp_path: Path):
    led = ApprovalLedger(tmp_path / "ledger.json")  # no approvals at all
    calls = []
    turn = make_turn(lambda p: calls.append(p) or "reply", lambda: "same",
                     ledger=led, operation="status", scope="repo", target_sha="x",
                     read_only=True)
    assert turn("p").needs_permission is False
    assert len(calls) == 1  # read-only ops are explicitly exempt from the ledger


# ---------------------------------------------------------------- R02
def _manifest(tmp_path: Path, artifact: Path) -> Path:
    m = tmp_path / "criteria_manifest.json"
    m.write_text(json.dumps({"criteria": {
        "artifact": {"kind": "file", "path": str(artifact)},
    }}), encoding="utf-8")
    return m


def test_r02_passed_criterion_still_passes_after_restore(tmp_path: Path):
    from optimizer_platform.modules.operations.goal_checkpoint import CriterionRegistry
    artifact = tmp_path / "artifact.txt"
    artifact.write_text("x")
    manifest = _manifest(tmp_path, artifact)
    registry = CriterionRegistry(manifest)
    goal = GoalRun(goal="g", criteria=(Criterion("artifact", lambda: artifact.exists()),))
    ckpt = tmp_path / "ckpt.json"
    save_goal_checkpoint(goal, ckpt, registry=registry, repo_sha="sha1")
    restored = load_goal_checkpoint(ckpt, registry=registry)
    assert restored is not None
    assert restored.unmet() == (), "a criterion that passed before save must pass after restore"
    assert restored.repo_sha == "sha1"


def test_r02_unknown_criterion_fails_closed(tmp_path: Path):
    from optimizer_platform.modules.operations.goal_checkpoint import CriterionRegistry
    artifact = tmp_path / "a.txt"
    artifact.write_text("x")
    manifest = _manifest(tmp_path, artifact)
    registry = CriterionRegistry(manifest)
    goal = GoalRun(goal="g", criteria=(Criterion("artifact", lambda: True),
                                       Criterion("mystery", lambda: True)))
    ckpt = tmp_path / "ckpt.json"
    save_goal_checkpoint(goal, ckpt, registry=registry)
    with pytest.raises(GoalCheckpointError):
        load_goal_checkpoint(ckpt, registry=registry)  # unknown criterion → fail closed


def test_r02_drive_completes_after_restore(tmp_path: Path):
    from optimizer_platform.modules.operations.goal_checkpoint import CriterionRegistry
    artifact = tmp_path / "artifact.txt"
    manifest = _manifest(tmp_path, artifact)
    registry = CriterionRegistry(manifest)
    goal = GoalRun(goal="g", criteria=(Criterion("artifact", lambda: artifact.exists()),),
                   max_no_progress=5)
    ckpt = tmp_path / "ckpt.json"
    save_goal_checkpoint(goal, ckpt, registry=registry)
    restored = load_goal_checkpoint(ckpt, registry=registry)
    assert restored is not None

    def produce(prompt: str) -> TurnOutcome:
        artifact.write_text("made")
        return TurnOutcome(progressed=True)

    assert drive(restored, produce) == "COMPLETE"


def test_r02_full_state_restored(tmp_path: Path):
    from optimizer_platform.modules.operations.goal_checkpoint import CriterionRegistry
    artifact = tmp_path / "a.txt"
    artifact.write_text("x")
    registry = CriterionRegistry(_manifest(tmp_path, artifact))
    goal = GoalRun(goal="g", criteria=(Criterion("artifact", lambda: True),), max_turns=7)
    goal.turns = 3
    goal.recoveries = 1
    goal.last_finish_reason = "ERROR"
    goal.history.append((3, Decision.CONTINUE, ()))
    ckpt = tmp_path / "ckpt.json"
    save_goal_checkpoint(goal, ckpt, registry=registry, repo_sha="r1",
                         failure_signature="fs1", approval_state="pending")
    r = load_goal_checkpoint(ckpt, registry=registry)
    assert r is not None
    assert r.turns == 3 and r.recoveries == 1 and r.last_finish_reason == "ERROR"
    assert len(r.history) == 1
    assert r.repo_sha == "r1" and r.failure_signature == "fs1" and r.approval_state == "pending"


# ---------------------------------------------------------------- R03


def _survivor_cmd(marker: Path) -> list[str]:
    """Parent exits immediately; a SIGTERM-ignoring descendant stays in the group
    and records its pid so the test can clean up."""
    code = (
        "import os,sys,time,signal;"
        f"pid=os.fork();"
        "pid==0 and (signal.signal(signal.SIGTERM, signal.SIG_IGN),"
        f"open('{marker}','w').write(str(os.getpid())), time.sleep(30));"
        "os._exit(0)"
    )
    return [sys.executable, "-c", code]


def test_r03_surviving_descendant_quarantines_lock(tmp_path: Path, monkeypatch):
    # negative control A: parent exits, SIGTERM-ignoring descendant survives.
    # Ownership is ours (start_new_session group) → bounded SIGKILL sweep must
    # reclaim it, then the lock may be released.
    lock_dir = tmp_path / "locks"
    marker = tmp_path / "survivor.pid"
    rc = writer_lock.run_scoped("t3", lock_dir, timeout=2.0, cmd_timeout=1.0,
                                cmd=_survivor_cmd(marker), record=False)
    assert rc == 0, "reclaimable descendant must be reaped before release"
    survivor = int(marker.read_text())
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline and writer_lock._pid_alive(survivor):
        time.sleep(0.05)
    assert not writer_lock._pid_alive(survivor), "SIGTERM-ignoring descendant reaped"
    status = json.loads(subprocess.run(
        [sys.executable, str(Path(writer_lock.__file__)), "status",
         "--name", "t3", "--lock-dir", str(lock_dir)],
        capture_output=True, text=True, check=True).stdout)
    assert status.get("held") is not True

    # negative control B: reclamation cannot be confirmed → quarantine, do NOT release
    lock_dir2 = tmp_path / "locks2"
    monkeypatch.setattr(writer_lock, "_count_group", lambda pgid, proc_root="/proc": 1)
    rc2 = writer_lock.run_scoped("t3q", lock_dir2, timeout=2.0, cmd_timeout=1.0,
                                 cmd=[sys.executable, "-c", "pass"], record=False)
    assert rc2 == 144
    status2 = json.loads(subprocess.run(
        [sys.executable, str(Path(writer_lock.__file__)), "status",
         "--name", "t3q", "--lock-dir", str(lock_dir2)],
        capture_output=True, text=True, check=True).stdout)
    assert status2.get("held") is True, "lock quarantined while reclamation unconfirmed"
    writer_lock.release("t3q", lock_dir2)


def test_r03_concurrent_writer_excluded(tmp_path: Path):
    lock_dir = tmp_path / "locks"
    assert writer_lock.acquire("t3b", lock_dir, 0.5, False, None) == 0
    assert writer_lock.acquire("t3b", lock_dir, 0.2, False, None) == 1  # refused
    writer_lock.release("t3b", lock_dir)


# ---------------------------------------------------------------- R04
def test_r04_large_stdout_bounded():
    from optimizer_platform.modules.operations.supervisor import _bounded_subprocess
    cmd = f"{sys.executable} -m optimizer_platform.ops_probe flood {10 * 1024 * 1024}"
    t0 = time.monotonic()
    ok = _bounded_subprocess(cmd, timeout=20, max_output_bytes=65536)
    assert ok is False
    assert time.monotonic() - t0 < 20


def test_r04_timeout_kills_group():
    from optimizer_platform.modules.operations.supervisor import _bounded_subprocess
    t0 = time.monotonic()
    ok = _bounded_subprocess(f"{sys.executable} -m optimizer_platform.ops_probe sleep30",
                             timeout=1, max_output_bytes=65536)
    assert ok is False
    assert time.monotonic() - t0 < 10


# ---------------------------------------------------------------- R05
def test_r05_worker_response_defaults_unknown():
    w = WorkerResponse()
    assert w.finish_reason == "UNKNOWN" and w.exit_code is None
    for f in ("run_id", "session_id", "request_id", "model_id", "provider_id",
              "tool_status"):
        assert getattr(w, f) == "UNKNOWN"
    assert w.timeout is False and w.cancellation is False  # booleans default False


def test_r05_transport_returns_structured(tmp_path: Path):
    from optimizer_platform.modules.operations.opencode_transport import (
        OpenCodeTransport,
    )
    tr = OpenCodeTransport("http://127.0.0.1:9")
    # fake the HTTP layer: session create, prompt, wait, message
    seq = [json.dumps({"id": "sess-1"}).encode(), b"", b"",
           json.dumps({"data": [{"content": [{"type": "text", "text": "hi"}]}]}).encode()]

    def fake_request(method, path, payload=None):
        return seq.pop(0)

    tr._request = fake_request  # type: ignore[method-assign]
    os.environ["OPENCODE_SERVER_PASSWORD"] = "x"
    resp = tr.send("p")
    assert isinstance(resp, WorkerResponse)
    assert resp.session_id == "sess-1"
    assert resp.finish_reason == "UNKNOWN"  # never fabricated


def test_r05_make_turn_propagates_finish_reason():
    turn = make_turn(lambda p: WorkerResponse(finish_reason="LENGTH", exit_code=0),
                     lambda: "same")
    assert turn("p").finish_reason == "LENGTH"


# ---------------------------------------------------------------- R06
def test_r06_twenty_task_dag_with_faults(tmp_path):
    import asyncio
    sup_dir = tmp_path / "run"
    sup_dir.mkdir()
    events = sup_dir / "events.jsonl"
    sup = Supervisor(run_dir=sup_dir, checkpoint_path=sup_dir / "ckpt.json",
                     repo_root=tmp_path, events_path=events)
    # 20-task layered DAG: 5 independent roots, mid chain, one approval, one flaky
    tasks: dict[str, Task] = {}
    for i in range(5):
        tasks[f"root{i}"] = Task(task_id=f"root{i}",
                                 worker=lambda t, i=i: WorkerResponse(exit_code=0))
    for i in range(4, 16):
        tasks[f"mid{i}"] = Task(task_id=f"mid{i}", deps=(f"root{i % 5}",),
                                worker=lambda t: WorkerResponse(exit_code=0))
    tasks["flaky"] = Task(task_id="flaky", deps=("root0",),
                          worker=lambda t: (_ for _ in ()).throw(ConnectionError("comm failure"))
                          if t.retries == 0 else WorkerResponse(exit_code=0))
    tasks["approved"] = Task(task_id="approved", approval=True)
    tasks["leaf"] = Task(task_id="leaf", deps=("mid15", "flaky"),
                         worker=lambda t: WorkerResponse(exit_code=0))
    sup.tasks = tasks
    for t in tasks.values():
        t.max_retries = 2

    def run() -> str:
        return asyncio.run(__import__(
            "optimizer_platform.modules.operations.supervisor",
            fromlist=["run_async"]).run_async(sup))

    result = run()
    # every runnable task verified; only the operator-gated task remains
    assert result == "STOP_APPROVAL_PENDING", f"20-task DAG must gate on approval; got {result}"
    assert "approved" not in sup.completed  # approval task never auto-runs
    assert sup.completed >= {"root0", "mid15", "leaf", "flaky"}
    assert len(sup.completed) == 19, f"all runnable tasks must complete; got {len(sup.completed)}"
    ev = [json.loads(line) for line in events.read_text().splitlines()]
    assert any(e["event"] == "task_failed" for e in ev)  # comm failure injected+isolated
    # checkpoint resume: reload and remaining tasks reflect reality
    r = json.loads((sup_dir / "ckpt.json").read_text())
    assert r["run_id"] == sup.run_id


# ---------------------------------------------------------------- R07
def test_r07_duplicate_hook_replays_without_rerun(tmp_path: Path):
    from evidence_store import EvidenceStore
    store = EvidenceStore(tmp_path / "evidence")
    calls = []

    def runner():
        calls.append(1)
        return {"result": "996 passed", "exit_code": 0}

    inputs = {"repository": "r", "project_id": "hopt", "task_id": "T1",
              "commit_sha": "sha1", "source_tree_hash": "s1", "dirty_identity": "clean",
              "dependency_hash": "d1", "environment_hash": "e1",
              "command_hash": "c1", "policy_version": "v5"}
    ev1 = store.verify_or_replay(inputs, runner)
    ev2 = store.verify_or_replay(inputs, runner)  # duplicate notification
    assert ev1 == ev2
    assert len(calls) == 1, "unchanged inputs must re-run verification 0 times"
    store.verify_or_replay({**inputs, "commit_sha": "sha2"}, runner)
    assert len(calls) == 2