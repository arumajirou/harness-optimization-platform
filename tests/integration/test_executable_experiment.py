from __future__ import annotations

import sys
from dataclasses import replace

from optimizer_platform.bootstrap.experiment_runner import ExperimentRunner
from optimizer_platform.contracts.execution import NOT_APPLICABLE, CostBreakdown
from optimizer_platform.integrations.evaluators.independent import IndependentVerifier
from optimizer_platform.integrations.fakes import FakeOptimizerA
from optimizer_platform.integrations.sandboxes.local import LocalSandboxRunner
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore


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

    def run(self, request):
        self.calls += 1
        result = super().run(request)
        target = (600_000 if request.config["model_ref"] == "base" else 500_000) // 2
        return replace(result, cost_breakdown=_cost(target))


def test_executable_experiment_promotes_and_recovers_without_duplicate_execution(tmp_path) -> None:
    command = (
        sys.executable,
        "-c",
        "from pathlib import Path; model=Path('model_ref.txt').read_text(); i=int(Path('input.txt').read_text()); scores=[0.1,0.2] if model=='base' else [0.9,0.8]; Path('score.txt').write_text(str(scores[i]))",
    )
    tasks = [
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
    assert store.get_execution_intent(first.report.evidence_id).dispatch_state == "COMPLETED"
    assert store.budget_snapshot("e")["settled_total"] == 1_100_000

    calls_after_first = runner.calls
    second = application.run_executable("e")
    assert second.resumed
    assert second.gate_status == "PASS"
    assert runner.calls == calls_after_first
    assert len(store.list_trials("e")) == 1

    rolled_back = store.rollback()
    assert rolled_back.active_hash == spec["baseline_hash"]
    store.close()
