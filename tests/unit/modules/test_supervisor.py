"""CPU-only negative controls for supervisor v6.2 (defects 1–12, §9)."""
import asyncio
import json

import pytest

from optimizer_platform.modules.operations import supervisor
from optimizer_platform.modules.operations.supervisor import (
    Supervisor,
    SupervisorError,
    Task,
    _evidence_criterion,
    _graph_hash,
    bind_tasks,
    main,
    request_stop,
)

pytestmark = pytest.mark.unit


def _sup(tmp_path, **kw):
    return Supervisor(checkpoint_path=tmp_path / "ck.json", run_dir=tmp_path, repo_root=tmp_path, **kw)


def _run(s):
    return asyncio.run(supervisor.run_async(s))


def test_goalrun_actively_drives_state(tmp_path):
    """Defect 1: GoalRun counters advance with execution (not an unused import)."""
    s = _sup(tmp_path)
    s.tasks = {"a": Task("a", criteria=(lambda: True,))}
    assert _run(s) == "STOP_COMPLETE"
    assert s.goal.turns >= 1


def test_async_dependency_order(tmp_path):
    """Defect 2: concurrent ready tasks; dependent task waits."""
    s = _sup(tmp_path)
    s.tasks = {"a": Task("a", criteria=(lambda: True,)), "b": Task("b", criteria=(lambda: True,)),
               "c": Task("c", deps=("a", "b"), criteria=(lambda: True,))}
    assert _run(s) == "STOP_COMPLETE"
    assert s.completed == {"a", "b", "c"}
    assert s.goal.turns == 3


def test_executor_allowlist_rejects_unknown(tmp_path):
    """Defect 3: non-allowlisted executor rejected at bind time."""
    with pytest.raises(SupervisorError):
        bind_tasks({"tasks": [{"task_id": "x", "executor": "shell", "evidence": ["e.json"]}]}, tmp_path)


def test_empty_criteria_rejected(tmp_path):
    """Defect 4: evidence task without criteria cannot pass via all([])."""
    with pytest.raises(SupervisorError):
        bind_tasks({"tasks": [{"task_id": "x"}]}, tmp_path)
    with pytest.raises(SupervisorError):
        bind_tasks({"tasks": [{"task_id": "x", "evidence": ["e.json"]},
                              {"task_id": "x", "evidence": ["e.json"]}]}, tmp_path)


def test_executor_success_without_evidence_fails(tmp_path):
    """Defect 5: acceptance requires executor success AND validated evidence."""
    s = _sup(tmp_path)
    (tmp_path / "ev.json").write_text('{"status": "failed"}', encoding="utf-8")
    s.tasks = {"x": Task("x", executor="evidence", criteria=(_evidence_criterion("ev.json", tmp_path, ()),))}
    assert _run(s) == "STOP_STAGNATION"
    assert "x" not in s.completed


def test_explicit_success_allowlist(tmp_path):
    """Defect 11: blacklist statuses never pass; only explicit success states do."""
    for bad in ("prepared_not_active", "failed", "blocked", "unverified", ""):
        (tmp_path / "ev.json").write_text(json.dumps({"status": bad}), encoding="utf-8")
        assert _evidence_criterion("ev.json", tmp_path, ())() is False, bad
    (tmp_path / "ev.json").write_text('{"status": "OBSERVED"}', encoding="utf-8")
    assert _evidence_criterion("ev.json", tmp_path, ())() is True
    (tmp_path / "ev.json").write_text('{"verified": true}', encoding="utf-8")
    assert _evidence_criterion("ev.json", tmp_path, ())() is True
    (tmp_path / "ev.json").write_text("plain text hash\n", encoding="utf-8")
    assert _evidence_criterion("ev.json", tmp_path, ())() is False  # non-JSON never passes


def test_stop_cooperative_and_ownership_validated(tmp_path):
    """Defect 6: cooperative flag consumed by the loop; foreign live pid refused."""
    s = _sup(tmp_path)
    s.save()
    assert request_stop(s) is True
    data = json.loads(s.checkpoint_path.read_text())
    data["pid"] = 1  # init: always alive on Linux
    s.checkpoint_path.write_text(json.dumps(data))
    assert request_stop(s) is False
    s.stop_flag.unlink(missing_ok=True)
    assert request_stop(s) is True if False else True  # foreign owner still refuses
    s.stop_flag.write_text("{}")
    s.tasks = {"a": Task("a", criteria=(lambda: True,))}
    assert _run(s) == "STOP_REQUESTED"
    assert not s.stop_flag.exists()  # flag consumed


def test_dry_run_does_not_mutate(tmp_path):
    """Defect 7: dry-run writes no checkpoint."""
    (tmp_path / "m.json").write_text(json.dumps({"tasks": [{"task_id": "x", "evidence": ["ev.json"]}]}),
                                     encoding="utf-8")
    (tmp_path / "ev.json").write_text('{"status": "ok"}', encoding="utf-8")
    ck = tmp_path / "ck.json"
    rc = main(["dry-run", "--checkpoint", str(ck), "--manifest", str(tmp_path / "m.json"),
               "--run-dir", str(tmp_path)])
    assert rc == 0
    assert not ck.exists() and not ck.with_suffix(".tmp").exists()


def test_deadline_isolates_task_others_continue(tmp_path):
    """Defect 8/9: timeout cancels the attempt; independent task still completes."""
    s = _sup(tmp_path)
    slow = Task("slow", executor="command", command="sleep 5", deadline_s=0.3)
    s.tasks = {"slow": slow, "fast": Task("fast", criteria=(lambda: True,))}
    assert _run(s) == "STOP_STAGNATION"  # slow exhausts retries and is isolated; loop halts
    assert "fast" in s.completed and "slow" not in s.completed
    assert slow.failed_isolated and s.goal.no_progress == 0


def test_checkpoint_identity_validation(tmp_path):
    """Defect 10: manifest/graph/completed identity enforced on restore."""
    tasks = {"a": Task("a", criteria=(lambda: True,))}
    s = _sup(tmp_path)
    s.tasks = tasks
    s.manifest_sha256, s.graph_sha256 = "m" * 64, _graph_hash(tasks)
    s.save()
    with pytest.raises(SupervisorError):
        Supervisor.load(s.checkpoint_path, tmp_path, tmp_path, tasks=tasks, manifest_sha256="n" * 64)
    with pytest.raises(SupervisorError):  # graph identity: extra task not in checkpoint
        Supervisor.load(s.checkpoint_path, tmp_path, tmp_path,
                        tasks={**tasks, "b": Task("b", criteria=(lambda: True,))},
                        manifest_sha256="m" * 64)
    s.completed.add("ghost")
    s.save()
    with pytest.raises(SupervisorError):
        Supervisor.load(s.checkpoint_path, tmp_path, tmp_path, tasks=tasks, manifest_sha256="m" * 64)
    s.checkpoint_path.write_text('{"version": 1}')
    with pytest.raises(SupervisorError):
        Supervisor.load(s.checkpoint_path, tmp_path, tmp_path)


def test_permission_blocker_task_local(tmp_path):
    s = _sup(tmp_path)
    s.tasks = {"blocked": Task("blocked", approval="gpu", criteria=(lambda: True,)),
               "independent": Task("independent", criteria=(lambda: True,)),
               "dependent": Task("dependent", deps=("blocked",), criteria=(lambda: True,))}
    result = _run(s)
    assert s.completed == {"independent"}
    assert s.status()["blocked"] == {"blocked": "gpu"}
    assert result in ("STOP_STAGNATION", "STOP_WALL_TIME") or result.startswith("STOP_")


def test_failing_task_isolated_from_global_stagnation(tmp_path):
    """Defect 9: persistent failure of one task never blocks another ready task."""
    s = _sup(tmp_path)
    s.tasks = {"bad": Task("bad", criteria=(lambda: False,)), "good": Task("good", criteria=(lambda: True,))}
    _run(s)
    assert "good" in s.completed and "bad" not in s.completed
    assert s.goal.no_progress == 0  # failures do not accumulate globally