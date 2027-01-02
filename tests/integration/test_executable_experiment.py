from __future__ import annotations

import sys
from dataclasses import replace
from typing import Any

import pytest

from optimizer_platform.bootstrap.experiment_runner import ExperimentRunner
from optimizer_platform.contracts.execution import NOT_APPLICABLE, CostBreakdown
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore
from optimizer_platform.integrations.evaluators.independent import IndependentVerifier
from optimizer_platform.integrations.fakes import FakeOptimizerA
from optimizer_platform.integrations.sandboxes.local import LocalSandboxRunner


def _cost(target: int) -> CostBreakdown:
    return CostBreakdown(
        target_agent=target,
        candidate_generation=NOT_APPLICABLE,
        reflection=NOT_APPLICABLE,
        judge=NOT_APPLICABLE,
        retries=NOT_APPLICABLE,
        local_compute=NOT_APPLICABLE,
    )


class CostControlledRunner(LocalSandboxRunner):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.calls = 0
        self.task_ids: list = []

    def run(self, request):
        self.calls += 1
        self.task_ids.append(request.task["task_id"])
        result = super().run(request)
        target = (600_000 if request.config["model_ref"] == "base" else 500_000) // 2
        return replace(result, cost_breakdown=_cost(target))


def _setup(tmp_path, candidate_extra=None):
    command = (
        sys.executable,
        "-c",
        (
            "from pathlib import Path; text=Path('input.txt').read_text(); "
            "score={'1': 0.1, '10': 0.9, '11': 0.8}[text]; "
            "Path('score.txt').write_text(str(score))"
        ),
    )
    tasks: list[dict[str, Any]] = [
        {
            "task_id": f"t{index}",
            "revision": "r1",
            "split": "validation",
            "input": str(index),
            "command": command,
            "verifier_ref": "score",
            "environment_digest": "env-1",
        }
        for index in (10, 11)
    ]
    registry = {
        (task["task_id"], "r1"): {
            "verifier_ref": "score",
            "split": "validation",
            "environment_digest": "env-1",
            "verifier_revision": "verifier-1",
        }
        for task in tasks
    }
    verifier_command = (
        sys.executable,
        "-c",
        (
            "import json; from pathlib import Path; score=float(Path('score.txt').read_text()); "
            "print(json.dumps({'score': score, 'success': True}))"
        ),
    )
    workspace_root = tmp_path / "workspaces"
    runner = CostControlledRunner(
        workspace_root,
        allowed_commands={command},
        local_compute_rate_micro_usd_per_second=1000,
    )
    verifier = IndependentVerifier(
        verifiers={"score": verifier_command},
        task_registry=registry,
        workspace_root=workspace_root,
        timeout_seconds=2,
    )
    candidate = {"model_ref": "candidate", "context_policy": {"max_chars": 2}}
    candidate.update(candidate_extra or {})
    store = SqliteStore(tmp_path / "executable.sqlite")
    store.create_experiment(
        experiment_id="e",
        baseline={"model_ref": "base", "context_policy": {"max_chars": 1}},
        candidate=candidate,
        budget_limit=10_000_000,
        quality_floor=0.5,
        tolerance=0.0,
        min_samples=2,
        baseline_quality=1.0,
        candidate_quality=1.0,
        details={
            "execution_mode": "executable",
            "tasks": tasks,
            "task_revision": "r1",
            "environment_revision": "env-1",
            "verifier_revision": "verifier-1",
            "optimizer_enabled": False,
            "reservation_micro_usd": 1_000_000,
            "baseline_reservation_micro_usd": 1_000_000,
            "cost_known": True,
        },
    )
    spec = store.get_experiment("e")
    store.promote(spec["baseline_hash"], spec["baseline_hash"], 0)
    application = ExperimentRunner(
        store=store,
        runner=runner,
        evaluator=verifier,
        budget=store,
        registry=store,
        events=store,
    )
    return store, application, runner


def test_executable_experiment_runs_tasks_promotes_and_resumes_without_duplicate_calls(
    tmp_path,
) -> None:
    store, application, runner = _setup(tmp_path)

    first = application.run_executable("e")

    assert first.gate_status == "PASS"
    assert first.promoted
    assert store.active() == first.candidate_hash
    assert len(store.list_trials("e")) == 1
    assert store.list_trials("e")[0]["status"] == "SUCCEEDED"
    assert runner.calls == 4
    assert (
        store.get_execution_intent(first.report.evidence_id).dispatch_state
        == "COMPLETED"
    )
    assert store.budget_snapshot("e")["settled_total"] == 1_100_000

    calls_after_first = runner.calls
    second = application.run_executable("e")
    assert second.resumed
    assert second.gate_status == "PASS"
    assert runner.calls == calls_after_first
    assert len(store.list_trials("e")) == 1
    store.close()


def test_executable_task_decomposition_orders_actual_calls(tmp_path) -> None:
    store, application, runner = _setup(
        tmp_path,
        {"task_decomposition": {"max_subtasks": 2, "order": [1, 0]}},
    )

    first = application.run_executable("e")

    assert first.gate_status == "PASS"
    assert runner.task_ids == ["t10", "t11", "t11", "t10"]
    store.close()


@pytest.mark.parametrize("strip_config", [False, True])
def test_executable_persisted_config_does_not_reintroduce_credentials(
    tmp_path, strip_config
) -> None:
    store, application, _ = _setup(tmp_path, {"api_key": "config-secret"})
    if strip_config:
        delegate = application.runner

        class StripConfigRunner:
            def run(self, request):
                return replace(delegate.run(request), config=None)

        application.runner = StripConfigRunner()

    first = application.run_executable("e")

    assert first.gate_status == "PASS"
    persisted = store.get_execution(first.report.evidence_id)
    assert "config-secret" not in str(persisted.config)
    assert persisted.config["api_key"] == "[REDACTED]"
    store.close()


def test_executable_experiment_promotes_and_recovers_without_duplicate_execution(
    tmp_path,
) -> None:
    command = (
        sys.executable,
        "-c",
        "from pathlib import Path; model=Path('model_ref.txt').read_text(); i=int(Path('input.txt').read_text()); scores=[0.1,0.2] if model=='base' else [0.9,0.8]; Path('score.txt').write_text(str(scores[i]))",
    )
    tasks: list[dict[str, Any]] = [
        {
            "task_id": f"t{index}",
            "revision": "r1",
            "split": "validation",
            "input": str(index - 1),
            "command": command,
            "verifier_ref": "score",
            "environment_digest": "env-1",
        }
        for index in (1, 2)
    ]
    registry = {
        (task["task_id"], "r1"): {
            "verifier_ref": "score",
            "split": "validation",
            "environment_digest": "env-1",
            "verifier_revision": "verifier-1",
        }
        for task in tasks
    }
    verifier_command = (
        sys.executable,
        "-c",
        "import json; from pathlib import Path; score=float(Path('score.txt').read_text()); print(json.dumps({'score': score, 'success': True}))",
    )
    workspace_root = tmp_path / "workspaces"
    runner = CostControlledRunner(
        workspace_root,
        allowed_commands={command},
        local_compute_rate_micro_usd_per_second=1000,
    )
    verifier = IndependentVerifier(
        verifiers={"score": verifier_command},
        task_registry=registry,
        workspace_root=workspace_root,
        timeout_seconds=2,
    )
    store = SqliteStore(tmp_path / "executable.sqlite")
    store.create_experiment(
        experiment_id="e",
        baseline={"model_ref": "base", "prompt_ref": "p"},
        candidate={"model_ref": "candidate", "prompt_ref": "p"},
        budget_limit=10_000_000,
        quality_floor=0.5,
        tolerance=0.0,
        min_samples=2,
        baseline_quality=1.0,
        candidate_quality=1.0,
        details={
            "execution_mode": "executable",
            "tasks": tasks,
            "task_revision": "r1",
            "environment_revision": "env-1",
            "verifier_revision": "verifier-1",
            "optimizer_enabled": True,
            "reservation_micro_usd": 1_000_000,
            "baseline_reservation_micro_usd": 1_000_000,
            "cost_known": True,
        },
    )
    spec = store.get_experiment("e")
    assert spec is not None
    store.promote(spec["baseline_hash"], spec["baseline_hash"], 0)
    optimizer = FakeOptimizerA(
        options=[{"model_ref": "candidate"}],
        feedback=[1],
        cost_breakdown=CostBreakdown(
            target_agent=NOT_APPLICABLE,
            candidate_generation=NOT_APPLICABLE,
            reflection=NOT_APPLICABLE,
            judge=NOT_APPLICABLE,
            retries=NOT_APPLICABLE,
            local_compute=0,
        ),
    )
    application = ExperimentRunner(
        store=store,
        runner=runner,
        evaluator=verifier,
        optimizer=optimizer,
        budget=store,
        registry=store,
        events=store,
    )

    first = application.run_executable("e")

    assert first.gate_status == "PASS"
    assert first.promoted
    assert first.candidate_hash != spec["baseline_hash"]
    assert store.active() == first.candidate_hash
    assert len(store.list_trials("e")) == 1
    assert store.list_trials("e")[0]["status"] == "SUCCEEDED"
    assert runner.calls == 4
    assert first.report is not None
    assert first.report.evidence_id is not None
    completed_intent = store.get_execution_intent(first.report.evidence_id)
    assert completed_intent is not None
    assert completed_intent.dispatch_state == "COMPLETED"
    budget_snapshot = store.budget_snapshot("e")
    assert budget_snapshot is not None
    assert budget_snapshot["settled_total"] == 1_100_000

    calls_after_first = runner.calls
    second = application.run_executable("e")
    assert second.resumed
    assert second.gate_status == "PASS"
    assert runner.calls == calls_after_first
    assert len(store.list_trials("e")) == 1

    rolled_back = store.rollback()
    assert rolled_back.active_hash == spec["baseline_hash"]
    store.close()
