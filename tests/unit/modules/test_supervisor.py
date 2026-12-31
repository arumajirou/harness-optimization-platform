"""CPU-only negative-control tests for the persistent supervisor (v6.0 §9)."""
import json

import pytest

from optimizer_platform.modules.operations.supervisor import Supervisor, Task, main

pytestmark = pytest.mark.unit


def _sup(tmp_path, **kw):
    return Supervisor(checkpoint_path=tmp_path / "ck.json", **kw)


def test_dependency_order_and_independent_ready_tasks(tmp_path):
    s = _sup(tmp_path)
    order = []
    s.tasks = {"b": Task("b", deps=("a",), executor=lambda t: order.append("b") or True),
               "a": Task("a", executor=lambda t: order.append("a") or True),
               "c": Task("c", executor=lambda t: order.append("c") or True)}
    assert s.run_to_completion() == "STOP_COMPLETE"
    assert order.index("a") < order.index("b")  # dependency-aware scheduling


def test_permission_blocker_is_task_local(tmp_path):
    s = _sup(tmp_path)
    s.tasks = {"blocked": Task("blocked", approval="gpu_benchmark", executor=lambda t: True),
               "independent": Task("independent", executor=lambda t: True),
               "dependent": Task("dependent", deps=("blocked",), executor=lambda t: True)}
    result = s.run_to_completion()
    assert result == "STOP_WAITING"  # blocked+dependent wait, but independent still ran
    assert "independent" in s.completed and "blocked" not in s.completed
    assert s.status()["blocked"] == {"blocked": "gpu_benchmark"}


def test_checkpoint_restart_restores_without_repeating(tmp_path):
    s = _sup(tmp_path)
    calls = []
    s.tasks = {"a": Task("a", executor=lambda t: calls.append("a") or True)}
    s.run_once()
    s2 = Supervisor.load(tmp_path / "ck.json", task_defs={"a": Task("a", executor=lambda t: calls.append("a") or True)})
    assert s2.completed == {"a"}
    assert s2.run_to_completion() == "STOP_COMPLETE"
    assert calls == ["a"]  # verified task not repeated


def test_invalid_checkpoint_rejected(tmp_path):
    (tmp_path / "ck.json").write_text('{"version": 999}', encoding="utf-8")
    with pytest.raises(ValueError):
        Supervisor.load(tmp_path / "ck.json")
    (tmp_path / "bad.json").write_text("not json", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        Supervisor.load(tmp_path / "bad.json")


def test_exhausted_retry_budget_stops_with_stagnation(tmp_path):
    s = _sup(tmp_path, max_no_progress=2)
    s.tasks = {"flaky": Task("flaky", max_retries=2, executor=lambda t: False)}
    result = s.run_to_completion()
    assert result == "STOP_STAGNATION"
    assert s.tasks["flaky"].retries >= 2


def test_executor_exception_counted_as_failure(tmp_path):
    s = _sup(tmp_path, max_no_progress=2)

    def boom(t):
        raise RuntimeError("agent exited before completion")

    s.tasks = {"a": Task("a", executor=boom)}
    assert s.run_to_completion() == "STOP_STAGNATION"
    assert "a" not in s.completed


def test_atomic_checkpoint_no_tmp_left(tmp_path):
    s = _sup(tmp_path)
    s.tasks = {"a": Task("a", executor=lambda t: True)}
    s.run_once()
    assert (tmp_path / "ck.json").exists()
    assert not (tmp_path / "ck.tmp").exists()


def test_cli_dry_run_and_status_idempotent(tmp_path):
    manifest = tmp_path / "m.json"
    manifest.write_text(json.dumps({"tasks": [
        {"task_id": "x", "evidence": ["ev.json"], "required": ["verified"]}]}), encoding="utf-8")
    (tmp_path / "ev.json").write_text('{"verified": true}', encoding="utf-8")
    ck = tmp_path / "ck.json"
    base = ["--checkpoint", str(ck), "--manifest", str(manifest), "--run-dir", str(tmp_path)]
    assert main(["dry-run", *base]) == 0
    assert main(["resume", *base]) == 0  # evidence passes -> task completes
    assert main(["status", *base]) == 0
    assert main(["resume", *base]) == 0  # idempotent: nothing left to do
    assert main(["approval-report", *base]) == 0
    data = json.loads(ck.read_text())
    assert data["completed"] == ["x"]