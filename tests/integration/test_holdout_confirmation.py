"""F06 (Issue #24): holdout confirmation boundaries for selection bias.

Synthetic fixtures only: the final set (holdout) is composed inside the
tests and no real or hidden dataset is stored.  These tests pin that a
candidate winning on the validation split is blocked by an independent
holdout evaluation, and that the holdout is never re-executed, never
re-evaluated on resume, and never leaked to the optimizer.
"""

from __future__ import annotations

import sys
from dataclasses import replace

import pytest

from optimizer_platform.bootstrap.experiment_runner import ExperimentRunner
from optimizer_platform.contracts.candidate import CandidateVersion
from optimizer_platform.contracts.evaluation import PairedTaskOutcome
from optimizer_platform.contracts.execution import (
    NOT_APPLICABLE,
    CostBreakdown,
    ExecutionResult,
)
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore
from optimizer_platform.integrations.evaluators.independent import IndependentVerifier
from optimizer_platform.integrations.fakes import FakeOptimizerA
from optimizer_platform.integrations.sandboxes.local import LocalSandboxRunner
from optimizer_platform.modules.evaluation.domain import (
    ComparisonPlan,
    GatePolicy,
    GateStatus,
    evaluate_gate,
)
from optimizer_platform.modules.tasks.domain import TaskSnapshot, visible_to_optimizer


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


class RecordingOptimizer(FakeOptimizerA):
    """FakeOptimizerA that records every ask context for leak inspection."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.contexts: list[dict] = []

    def ask(self, parent, context):
        self.contexts.append(dict(context))
        return super().ask(parent, context)


def _task_command(base_scores: dict, candidate_scores: dict) -> tuple:
    base = ", ".join(f"{index}: {value}" for index, value in base_scores.items())
    cand = ", ".join(f"{index}: {value}" for index, value in candidate_scores.items())
    return (
        sys.executable,
        "-c",
        "from pathlib import Path; "
        "model=Path('model_ref.txt').read_text(); "
        "i=int(Path('input.txt').read_text()); "
        "scores={'base': {" + base + "}, 'candidate': {" + cand + "}}; "
        "Path('score.txt').write_text(str(scores[model][i]))",
    )


_VERIFIER_COMMAND = (
    sys.executable,
    "-c",
    (
        "import json; from pathlib import Path; score=float(Path('score.txt').read_text()); "
        "print(json.dumps({'score': score, 'success': True}))"
    ),
)


def _tasks(prefix: str, command: tuple, split: str) -> list:
    return [
        {
            "task_id": f"{prefix}{index}",
            "revision": "r1",
            "split": split,
            "input": str(index),
            "command": command,
            "verifier_ref": "score",
            "environment_digest": "env-1",
        }
        for index in (0, 1)
    ]


def _registry(tasks: list) -> dict:
    return {
        (task["task_id"], "r1"): {
            "verifier_ref": "score",
            "split": task["split"],
            "environment_digest": "env-1",
            "verifier_revision": "verifier-1",
        }
        for task in tasks
    }


def _store(
    tmp_path,
    name: str,
    experiment_id: str,
    tasks: list,
    candidate: dict,
    *,
    min_samples: int = 2,
    optimizer_enabled: bool = False,
    optimizer_context: dict | None = None,
):
    store = SqliteStore(tmp_path / name)
    details = {
        "execution_mode": "executable",
        "tasks": tasks,
        "task_revision": "r1",
        "environment_revision": "env-1",
        "verifier_revision": "verifier-1",
        "optimizer_enabled": optimizer_enabled,
        "reservation_micro_usd": 1_000_000,
        "baseline_reservation_micro_usd": 1_000_000,
        "cost_known": True,
    }
    if optimizer_context is not None:
        details["optimizer_context"] = optimizer_context
    store.create_experiment(
        experiment_id=experiment_id,
        baseline={"model_ref": "base"},
        candidate=candidate,
        budget_limit=10_000_000,
        quality_floor=0.5,
        tolerance=0.0,
        min_samples=min_samples,
        baseline_quality=1.0,
        candidate_quality=1.0,
        details=details,
    )
    spec = store.get_experiment(experiment_id)
    assert spec is not None
    store.promote(spec["baseline_hash"], spec["baseline_hash"], 0)
    return store, spec


def _application(tmp_path, store, tasks, optimizer=None):
    runner = CostControlledRunner(
        tmp_path / "workspaces",
        allowed_commands={tasks[0]["command"]},
        local_compute_rate_micro_usd_per_second=1000,
    )
    verifier = IndependentVerifier(
        verifiers={"score": _VERIFIER_COMMAND},
        task_registry=_registry(tasks),
        workspace_root=tmp_path / "workspaces",
        timeout_seconds=2,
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
    return application, runner


def _policy_for(spec: dict) -> GatePolicy:
    return GatePolicy(
        quality_floor=spec["quality_floor"],
        tolerance=spec.get("tolerance", 0.0),
        min_samples=spec["min_samples"],
        confidence_level=spec.get("confidence_level", 0.95),
        min_cost_reduction=spec.get("min_cost_reduction", 0.0),
    )


def _holdout_command() -> tuple:
    # The candidate wins nowhere on the final set; the baseline is stronger.
    return _task_command({0: 0.9, 1: 0.8}, {0: 0.4, 1: 0.45})


def _validation_command() -> tuple:
    # The candidate is the validation-split winner.
    return _task_command({0: 0.5, 1: 0.55}, {0: 0.9, 1: 0.85})


def test_validation_winner_is_blocked_by_holdout_confirmation(tmp_path) -> None:
    validation_tasks = _tasks("v", _validation_command(), "validation")
    holdout_tasks = _tasks("h", _holdout_command(), "test")

    store_v, _ = _store(
        tmp_path,
        "validation.sqlite",
        "e-v",
        validation_tasks,
        {"model_ref": "candidate"},
        optimizer_enabled=True,
        optimizer_context={"stage": "validation"},
    )
    optimizer = RecordingOptimizer(options=[{"model_ref": "candidate"}], feedback=[0.0])
    application_v, _ = _application(
        tmp_path, store_v, validation_tasks, optimizer=optimizer
    )
    validation_run = application_v.run_executable("e-v")

    assert validation_run.gate_status == "PASS"
    assert validation_run.promoted
    assert store_v.active() == validation_run.candidate_hash
    assert validation_run.report.evaluation_split == "validation"

    store_h, spec_h = _store(
        tmp_path, "holdout.sqlite", "e-h", holdout_tasks, {"model_ref": "candidate"}
    )
    application_h, _ = _application(tmp_path, store_h, holdout_tasks)
    holdout_run = application_h.run_executable("e-h")

    # The same selected candidate is confirmed independently on the holdout.
    assert holdout_run.candidate_hash == validation_run.candidate_hash
    assert holdout_run.gate_status == "FAIL"
    assert "quality_regression" in holdout_run.reasons
    assert not holdout_run.promoted
    assert store_h.active() == spec_h["baseline_hash"]
    # Independent evaluation under a fresh evaluation ID, holdout-only split.
    assert holdout_run.report.evidence_id != validation_run.report.evidence_id
    assert holdout_run.report.evaluation_split == "test"


def test_holdout_is_not_reevaluated_on_resume(tmp_path) -> None:
    holdout_tasks = _tasks("h", _holdout_command(), "test")
    store, _spec = _store(
        tmp_path, "holdout.sqlite", "e-h", holdout_tasks, {"model_ref": "candidate"}
    )
    application, runner = _application(tmp_path, store, holdout_tasks)

    first = application.run_executable("e-h")
    assert first.gate_status == "FAIL"
    calls_after_first = runner.calls

    second = application.run_executable("e-h")
    assert second.resumed
    assert second.gate_status == "FAIL"
    # The final set is neither re-executed nor re-evaluated on resume.
    assert runner.calls == calls_after_first
    assert second.report.evidence_id == first.report.evidence_id
    assert len(store.list_trials("e-h")) == 1
    # Final evaluation count: exactly one persisted evaluation for the candidate.
    persisted = store.get_evaluation("e-h", first.candidate_hash)
    assert persisted is not None
    assert persisted.evidence_id == first.report.evidence_id


def test_insufficient_holdout_samples_block_promotion(tmp_path) -> None:
    holdout_tasks = _tasks(
        "h", _task_command({0: 0.6, 1: 0.55}, {0: 0.9, 1: 0.8}), "test"
    )
    store, spec = _store(
        tmp_path,
        "holdout.sqlite",
        "e-h",
        holdout_tasks,
        {"model_ref": "candidate"},
        min_samples=3,
    )
    application, _ = _application(tmp_path, store, holdout_tasks)

    run = application.run_executable("e-h")

    assert run.gate_status == "INCONCLUSIVE"
    assert "insufficient_samples" in run.reasons
    assert not run.promoted
    assert store.active() == spec["baseline_hash"]


def test_zero_variance_holdout_is_not_auto_pass(tmp_path) -> None:
    holdout_tasks = _tasks(
        "h", _task_command({0: 0.7, 1: 0.7}, {0: 0.7, 1: 0.7}), "test"
    )
    store, spec = _store(
        tmp_path, "holdout.sqlite", "e-h", holdout_tasks, {"model_ref": "candidate"}
    )
    application, _ = _application(tmp_path, store, holdout_tasks)

    run = application.run_executable("e-h")

    # Identical scores never manufacture a confidence bound or a PASS.
    assert run.gate_status == "INCONCLUSIVE"
    assert "zero_variance" in run.reasons
    assert run.gate_status != "PASS"
    assert not run.promoted
    assert store.active() == spec["baseline_hash"]


def test_optimizer_never_sees_final_holdout_results(tmp_path) -> None:
    # A12 boundary: the test split is never visible to the optimizer.
    test_snapshot = TaskSnapshot("h1", "r1", "test", "input", "score", "env-1")
    train_snapshot = TaskSnapshot("v1", "r1", "train", "input", "score", "env-1")
    assert not visible_to_optimizer(test_snapshot)
    assert visible_to_optimizer(train_snapshot)

    # The proposal path rejects protected final-set context keys.
    optimizer = RecordingOptimizer(options=[{"model_ref": "candidate"}], feedback=[0.0])
    with pytest.raises(ValueError, match="protected evidence"):
        optimizer.ask(
            CandidateVersion(config={"model_ref": "base"}), {"test_split": ["h1"]}
        )

    # A validation run leaves no holdout identity in the ask context.
    validation_tasks = _tasks("v", _validation_command(), "validation")
    store, _ = _store(
        tmp_path,
        "validation.sqlite",
        "e-v",
        validation_tasks,
        {"model_ref": "base"},
        optimizer_enabled=True,
        optimizer_context={"stage": "validation"},
    )
    recording = RecordingOptimizer(options=[{"model_ref": "candidate"}], feedback=[0.0])
    application, _ = _application(
        tmp_path, store, validation_tasks, optimizer=recording
    )
    application.run_executable("e-v")

    assert recording.contexts, "ask was never called"
    for context in recording.contexts:
        assert "test_split" not in context
        assert "hidden_tests" not in context
        assert "h1" not in str(context)
        assert "h2" not in str(context)


def test_duplicate_task_identity_is_rejected(tmp_path) -> None:
    # Counterexample: the same task ID/revision double-counted on one side.
    verifier = IndependentVerifier(
        verifiers={"score": _VERIFIER_COMMAND},
        task_registry={},
        workspace_root=tmp_path,
        timeout_seconds=2,
    )
    duplicate_output = [
        {"task": {"task_id": "t1", "revision": "r1"}, "workspace": "/nonexistent"},
        {"task": {"task_id": "t1", "revision": "r1"}, "workspace": "/nonexistent"},
    ]
    baseline = ExecutionResult(
        config_hash="baseline",
        task_revision="r1",
        environment_revision="env-1",
        terminal_status="SUCCEEDED",
        cost_breakdown=_cost(100),
        idempotency_key="evidence-1",
        output=duplicate_output,
    )
    candidate = replace(baseline, config_hash="candidate", idempotency_key="evidence-2")

    report = verifier.evaluate(
        baseline, candidate, GatePolicy(quality_floor=0.5, min_samples=2)
    )

    assert report.gate_status == "INCONCLUSIVE"
    assert "duplicate_task_identity" in report.reasons

    # Pair level: a duplicate paired identity is invalid evidence, never a PASS.
    pair = PairedTaskOutcome(
        "t1",
        1,
        1,
        task_revision="r1",
        baseline_verifier_success=True,
        candidate_verifier_success=True,
    )
    gate = evaluate_gate(
        GatePolicy(quality_floor=0.5, tolerance=0.0, min_samples=2),
        paired_outcomes=[pair, pair],
        baseline_cost=_cost(100),
        candidate_cost=_cost(50),
        strict_evidence=True,
    )
    assert gate.status is not GateStatus.PASS
    assert "invalid_quality_evidence" in gate.reasons


def test_holdout_plan_is_fixed_before_confirmation_and_detects_later_change(
    tmp_path,
) -> None:
    holdout_tasks = _tasks("h", _holdout_command(), "test")
    store, spec = _store(
        tmp_path, "holdout.sqlite", "e-h", holdout_tasks, {"model_ref": "candidate"}
    )
    application, _ = _application(tmp_path, store, holdout_tasks)

    # The plan digest is fixed before the confirmation run (the first proposal
    # of the selection phase already happened on the validation split).
    plan = ComparisonPlan.from_experiment(
        baseline_hash=spec["baseline_hash"],
        tasks=spec["tasks"],
        verifier_digest=spec["verifier_revision"],
        policy=_policy_for(spec),
        selection_rule="validation_argmax",
    )
    run = application.run_executable("e-h")
    assert run.gate_status == "FAIL"

    # Unchanged experiment data still matches after the run.
    spec_after = store.get_experiment("e-h")
    assert plan.matches(
        ComparisonPlan.from_experiment(
            baseline_hash=spec_after["baseline_hash"],
            tasks=spec_after["tasks"],
            verifier_digest=spec_after["verifier_revision"],
            policy=_policy_for(spec_after),
            selection_rule="validation_argmax",
        )
    )

    # A post-hoc change of the final-set data surfaces as a digest mismatch.
    tampered = [{"task_id": "h1", "revision": "r9", "split": "test"}]
    store.update_experiment_details("e-h", {"tasks": tampered})
    spec_tampered = store.get_experiment("e-h")
    assert not plan.matches(
        ComparisonPlan.from_experiment(
            baseline_hash=spec_tampered["baseline_hash"],
            tasks=spec_tampered["tasks"],
            verifier_digest=spec_tampered["verifier_revision"],
            policy=_policy_for(spec_tampered),
            selection_rule="validation_argmax",
        )
    )
