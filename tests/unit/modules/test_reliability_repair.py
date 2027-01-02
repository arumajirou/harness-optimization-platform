"""Reliability repair v1.0 — T04/T05/T06/T07 gap tests (RED→GREEN).

T04: approval decided by an approval ledger bound to operation+scope+sha,
     not by body-text markers.
T05: structured finish/stop contract (finish_reason, UNKNOWN default,
     cancellation distinguished, no guessing).
T06: task graph rejects cycles, unknown deps, duplicate ids before start.
T07: checkpoint persists denominator + failure signature; restore validates.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from optimizer_platform.modules.operations.approval_ledger import ApprovalLedger
from optimizer_platform.modules.operations.goal_run import (
    Criterion,
    Decision,
    GoalRun,
    TurnOutcome,
    make_turn,
)
from optimizer_platform.modules.operations.supervisor import (
    Supervisor,
    SupervisorError,
    Task,
    bind_tasks,
)


# ---------------------------------------------------------------- T06 DAG
def _tasks(spec: dict[str, tuple[str, ...]]) -> dict[str, Task]:
    return {tid: Task(task_id=tid, deps=d) for tid, d in spec.items()}


def test_t06_cycle_rejected():
    with pytest.raises(SupervisorError):
        bind_tasks({"tasks": [
            {"task_id": "a", "deps": ["b"], "evidence": ["x.json"]},
            {"task_id": "b", "deps": ["a"], "evidence": ["x.json"]},
        ]}, Path("."))


def test_t06_unknown_dep_rejected():
    with pytest.raises(SupervisorError):
        bind_tasks({"tasks": [{"task_id": "a", "deps": ["ghost"], "evidence": ["x.json"]}]}, Path("."))


def test_t06_duplicate_id_rejected():
    with pytest.raises(SupervisorError):
        bind_tasks({"tasks": [
            {"task_id": "a", "evidence": ["x.json"]},
            {"task_id": "a", "evidence": ["x.json"]},
        ]}, Path("."))


def test_t06_valid_graph_accepted_and_ordered():
    tasks = bind_tasks({"tasks": [
        {"task_id": "a", "evidence": ["a.json"]},
        {"task_id": "b", "deps": ["a"], "evidence": ["b.json"]},
    ]}, Path("."))
    assert set(tasks) == {"a", "b"}


def test_t06_run_async_refuses_cycle_before_starting(tmp_path):
    sup = Supervisor(checkpoint_path=tmp_path / "cp.json", run_dir=tmp_path, repo_root=Path("."))
    sup.tasks = _tasks({"a": ("b",), "b": ("a",)})
    sup.graph_sha256 = "g"
    import asyncio
    with pytest.raises(SupervisorError):
        asyncio.run(_run(sup))


async def _run(sup):
    from optimizer_platform.modules.operations.supervisor import run_async
    return await run_async(sup)


# ---------------------------------------------------------------- T05 contract
def test_t05_finish_reason_defaults_unknown_and_recorded():
    run = GoalRun(goal="g", criteria=(Criterion("c", lambda: False),))
    out = TurnOutcome(progressed=True)
    assert out.finish_reason == "UNKNOWN"
    run.record_turn(out)
    assert run.last_finish_reason == "UNKNOWN"


def test_t05_cancellation_distinguished_from_budget():
    run = GoalRun(goal="g", criteria=(Criterion("c", lambda: False),), max_turns=1)
    dec = run.record_turn(TurnOutcome(progressed=False, finish_reason="CANCELLED"))
    assert dec is Decision.STOP_CANCELLED


def test_t05_transport_error_retryable_not_complete():
    run = GoalRun(goal="g", criteria=(Criterion("c", lambda: False),))
    dec = run.record_turn(TurnOutcome(progressed=False, failed=True, finish_reason="TRANSPORT_ERROR"))
    assert dec is Decision.CONTINUE
    assert run.last_finish_reason == "TRANSPORT_ERROR"


def test_t05_body_completion_text_never_completes():
    replies = iter(["完了しました", "次回実施します", "最終報告です"])
    state = {"snap": "s1"}
    turn = make_turn(send=lambda p: next(replies),
                     snapshot=lambda: state["snap"],
                     operation="impl", scope="repo", target_sha="abc",
                     ledger=ApprovalLedger(Path("/nonexistent-ledger.json")))
    run = GoalRun(goal="g", criteria=(Criterion("c", lambda: False),), max_turns=2)
    dec = run.record_turn(turn("p"))
    assert dec is Decision.ASK_PERMISSION  # ledger has no approval → ask, text ignored


# ---------------------------------------------------------------- T04 ledger
def test_t04_ledger_binds_operation_scope_sha_and_expiry(tmp_path):
    led = ApprovalLedger(tmp_path / "ledger.json")
    led.approve("push", "branch:feat/x", "sha123", expires_at=time.time() + 60)
    assert led.authorized("push", "branch:feat/x", "sha123") is True
    assert led.authorized("push", "branch:feat/other", "sha123") is False
    assert led.authorized("merge", "branch:feat/x", "sha123") is False
    assert led.authorized("push", "branch:feat/x", "sha999") is False
    led2 = ApprovalLedger(tmp_path / "l2.json")
    led2.approve("op", "s", "h", expires_at=time.time() - 1)
    assert led2.authorized("op", "s", "h") is False  # expired → not authorized


def test_t04_make_turn_uses_ledger_not_marker(tmp_path):
    led = ApprovalLedger(tmp_path / "ledger.json")
    led.approve("impl", "repo", "sha1", expires_at=time.time() + 60)
    turn = make_turn(send=lambda p: "NEED_PERMISSION: something",
                     snapshot=lambda: "s",
                     operation="impl", scope="repo", target_sha="sha1", ledger=led)
    run = GoalRun(goal="g", criteria=(Criterion("c", lambda: False),))
    assert run.record_turn(turn("p")) is Decision.CONTINUE  # ledger authorizes; marker ignored


# ---------------------------------------------------------------- T07 checkpoint
def test_t07_checkpoint_persists_denominator_and_failure_signature(tmp_path):
    sup = Supervisor(checkpoint_path=tmp_path / "cp.json", run_dir=tmp_path, repo_root=Path("."))
    sup.tasks = _tasks({"a": (), "b": ("a",)})
    sup.graph_sha256 = "g"
    sup.failure_signature = "exit=2:lint"
    sup.save()
    data = json.loads((tmp_path / "cp.json").read_text())
    assert data["denominator"] == 2
    assert data["failure_signature"] == "exit=2:lint"
    reloaded = Supervisor.load(tmp_path / "cp.json", tmp_path, Path("."))
    assert reloaded.failure_signature == "exit=2:lint"


def test_t07_restore_rejects_denominator_change(tmp_path):
    sup = Supervisor(checkpoint_path=tmp_path / "cp.json", run_dir=tmp_path, repo_root=Path("."))
    sup.tasks = _tasks({"a": ()})
    sup.graph_sha256 = "g"
    sup.save()
    with pytest.raises(SupervisorError):
        Supervisor.load(tmp_path / "cp.json", tmp_path, Path("."),
                        tasks=_tasks({"a": (), "b": ()}), manifest_sha256="")

# ---------- v2: T04 text-approval abolished ----------

def test_t04_no_ledger_never_asks_by_text():
    """§3: without a ledger, body text alone must not create an approval ask."""
    turn = make_turn(send=lambda p: "OK NEED_PERMISSION: do it",
                     snapshot=lambda: "s")
    outcome = turn("p")
    assert outcome.needs_permission is False  # marker text ignored without ledger


# ---------- v2: T05 finish_reason propagation ----------

def test_t05_adapter_finish_reason_reaches_stop():
    g = GoalRun(goal="g", criteria=(Criterion("c", lambda: False),), max_turns=10)
    turn = make_turn(send=lambda p: {"text": "done", "finish_reason": "CANCELLED"},
                     snapshot=lambda: "s")
    decision = g.record_turn(turn("p"))
    assert decision is Decision.STOP_CANCELLED
    assert g.last_finish_reason == "CANCELLED"


def test_t05_error_finish_reason_retryable():
    g = GoalRun(goal="g", criteria=(Criterion("c", lambda: False),), max_turns=10)
    turn = make_turn(send=lambda p: {"text": "", "finish_reason": "ERROR"},
                     snapshot=lambda: "s")
    decision = g.record_turn(turn("p"))
    assert decision is Decision.CONTINUE
    assert g.turns == 1  # retryable, not a stop


# ---------- v2: T06 failed dependency ----------

def test_t06_failed_dependency_blocks_dependent(tmp_path):
    import asyncio
    tasks = {"a": Task("a", (), (lambda: False,)),
             "b": Task("b", ("a",), (lambda: True,))}
    sup = Supervisor(checkpoint_path=tmp_path / "cp.json", run_dir=tmp_path, repo_root=tmp_path,
                     tasks=tasks, graph_sha256="g")
    from optimizer_platform.modules.operations.supervisor import run_async
    status = asyncio.run(run_async(sup))
    assert status == "STOP_STAGNATION"
    assert "b" not in sup.completed  # dependent never starts after dependency fails


# ---------- v2: T07 checkpoint restores retries/approval/remaining ----------

def test_t07_checkpoint_restores_retries_and_remaining(tmp_path):
    tasks = {"a": Task("a", (), (lambda: True,)), "b": Task("b", ("a",), (lambda: True,))}
    sup = Supervisor(checkpoint_path=tmp_path / "cp.json", run_dir=tmp_path, repo_root=tmp_path,
                     tasks=tasks, graph_sha256="g")
    sup.tasks["a"].retries = 2
    sup.approval_state = "pending:push"
    sup.completed = {"a", "b"}
    sup.save()
    sup2 = Supervisor.load(tmp_path / "cp.json", tmp_path, tmp_path)
    assert sup2.tasks["a"].retries == 2
    assert sup2.approval_state == "pending:push"
    assert sup2.status()["remaining"] == []


# ---------- v2: T16 starvation ----------

def test_t16_independent_task_continues_under_block_and_failure(tmp_path):
    import asyncio
    tasks = {
        "ap": Task("ap", (), (lambda: True,), approval="need-approval"),
        "bf": Task("bf", (), (lambda: False,), max_retries=0),
        "cc": Task("cc", (), (lambda: True,)),
    }
    sup = Supervisor(checkpoint_path=tmp_path / "cp.json", run_dir=tmp_path, repo_root=tmp_path,
                     tasks=tasks, graph_sha256="g")
    from optimizer_platform.modules.operations.supervisor import run_async
    status = asyncio.run(run_async(sup))
    assert "cc" in sup.completed  # independent READY task continued
    assert status != "STOP_COMPLETE"


# ---------- v2: T17 structured events + E2E control path ----------

def test_t17_events_record_control_path(tmp_path):
    import asyncio
    def write_a() -> bool:
        (tmp_path / "a.txt").write_text("done")
        return True
    tasks = {"a": Task("a", (), (write_a,))}
    sup = Supervisor(checkpoint_path=tmp_path / "cp.json", run_dir=tmp_path, repo_root=tmp_path,
                     tasks=tasks, graph_sha256="g")
    sup.events_path = tmp_path / "events.jsonl"
    from optimizer_platform.modules.operations.supervisor import run_async
    asyncio.run(run_async(sup))
    events = [json.loads(line) for line in sup.events_path.read_text().splitlines()]
    kinds = {e["event"] for e in events}
    assert {"task_started", "task_verified", "run_stopped"} <= kinds
    started = next(e for e in events if e["event"] == "task_started")
    for field in ("run_id", "task_id", "session_id", "request_id", "model_id",
                  "provider_id", "finish_reason", "tool_status", "exit_code",
                  "timeout", "cancellation", "context_compaction",
                  "remaining_tasks", "checkpoint_id"):
        assert field in started
    assert "a" in sup.completed


def test_t17_exit_zero_without_evidence_not_verified(tmp_path):
    import asyncio
    tasks = {"a": Task("a", (), (lambda: False,))}  # criteria fail -> never VERIFIED
    sup = Supervisor(checkpoint_path=tmp_path / "cp.json", run_dir=tmp_path, repo_root=tmp_path,
                     tasks=tasks, graph_sha256="g")
    from optimizer_platform.modules.operations.supervisor import run_async
    asyncio.run(run_async(sup))
    assert "a" not in sup.completed


# ---------- v2: T11/T12 checkpoint reload after compaction ----------

def test_t11_manifest_and_goal_state_reload(tmp_path):
    from optimizer_platform.modules.operations import goal_checkpoint
    g = GoalRun(goal="goal-x", criteria=(Criterion("c", lambda: True),), max_turns=5)
    g.record_turn(TurnOutcome(True))
    p = tmp_path / "goal_checkpoint.json"
    manifest = tmp_path / "c_manifest.json"
    manifest.write_text(json.dumps({"criteria": {"c": {"kind": "file", "path": str(tmp_path / "c.txt")}}}))
    (tmp_path / "c.txt").write_text("x")
    registry = goal_checkpoint.CriterionRegistry(manifest)
    goal_checkpoint.save_goal_checkpoint(g, p, registry=registry)
    g2 = goal_checkpoint.load_goal_checkpoint(p, registry=registry)
    assert g2 is not None
    assert g2.goal == "goal-x"
    assert g2.turns == g.turns == 1
    assert g2.max_turns == 5
    assert g2.last_finish_reason == "UNKNOWN"
    assert goal_checkpoint.required_fields_intact(g2)


# ---------- v2: §7 evidence store binding ----------

def test_evidence_store_replays_bound_evidence(tmp_path):
    from scripts.quality import evidence_store
    store = evidence_store.EvidenceStore(tmp_path / "ev")
    inputs = {"repository": "r", "project_id": "hopt", "task_id": "T1",
              "commit_sha": "sha1", "source_tree_hash": "s1", "dirty_identity": "clean",
              "dependency_hash": "d1", "environment_hash": "e1",
              "command_hash": "c1", "policy_version": "v5"}
    store.record(inputs, {"pytest": "87 passed", "exit_code": 0})
    assert store.replay(inputs) == {"pytest": "87 passed", "exit_code": 0}
    assert store.replay(dict(inputs, environment_hash="e2")) is None
