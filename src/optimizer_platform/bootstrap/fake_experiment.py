"""Bootstrap: assemble the fake end-to-end experiment loop."""

from __future__ import annotations

from dataclasses import dataclass

from optimizer_platform.bootstrap.experiment_runner import ExperimentRunner
from optimizer_platform.contracts.evaluation import (
    EvaluationEvidence,
    PairedTaskOutcome,
)
from optimizer_platform.contracts.execution import (
    NOT_APPLICABLE,
    CostBreakdown,
    ExecutionResult,
)
from optimizer_platform.integrations.fakes import FakeRunner
from optimizer_platform.modules.evaluation.domain import (
    GatePolicy,
    GateResult,
    GateStatus,
    PairedEvaluator,
    evaluate_gate,
)
from optimizer_platform.modules.experiments.domain import Budget, Trial, TrialStatus
from optimizer_platform.modules.registry.domain import Deployment, HarnessVersion


@dataclass
class FakeExperimentResult:
    gate: GateResult
    deployment: Deployment
    promoted_hash: str | None
    rolled_back_to: str | None


def _fake_pairs(baseline_quality: float, candidate_quality: float, sample_count: int) -> list[PairedTaskOutcome]:
    """Create explicit binary fake evidence from demonstration parameters."""

    if sample_count < 1:
        raise ValueError("sample_count must be positive")
    values = []
    for quality in (baseline_quality, candidate_quality):
        if not 0.0 <= quality <= 1.0:
            raise ValueError("fake quality must be between 0 and 1")
        values.append(min(sample_count, max(0, round(quality * sample_count))))
    baseline_success, candidate_success = values
    pairs = []
    for index in range(sample_count):
        baseline_verdict = index < baseline_success
        candidate_verdict = index < candidate_success
        baseline_score = float(baseline_verdict)
        candidate_score = float(candidate_verdict)
        if baseline_verdict and baseline_success > 0:
            # Fake continuous quality may vary while the independent verifier
            # verdict remains explicit.  This avoids treating identical
            # observations as proof of a zero-variance population.
            baseline_score = max(0.0, baseline_quality - (0.01 if index % 2 == 0 else 0.0))
        if candidate_verdict and candidate_success > 0:
            candidate_score = candidate_quality
        pairs.append(
            PairedTaskOutcome(
                task_id=str(index),
                baseline=baseline_score,
                candidate=candidate_score,
                task_revision="r1",
                baseline_verifier_success=baseline_verdict,
                candidate_verifier_success=candidate_verdict,
            )
        )
    return pairs


def _content_hash(version: HarnessVersion, side: str) -> str:
    """Fail closed: promotion and trial records require a concrete identity."""

    content_hash = version.content_hash
    if not content_hash:
        raise ValueError(f"{side} candidate requires a content hash")
    return content_hash


def run_fake_experiment(
    baseline: HarnessVersion,
    candidate: HarnessVersion,
    budget_limit: int,
    policy: GatePolicy,
    baseline_quality: float,
    candidate_quality: float,
    cost_known: bool = True,
    sample_count: int = 10,
) -> FakeExperimentResult:
    """One full loop: reserve -> run -> gate -> promote -> simulate regression -> rollback."""
    budget = Budget(limit_micro_usd=budget_limit)
    runner = FakeRunner()
    deployment = Deployment()
    # Seed the baseline as the initial active version so rollback has a target.
    baseline_hash = _content_hash(baseline, "baseline")
    deployment.promote(baseline_hash, evaluated_hash=baseline_hash, expected_generation=0)

    pairs = _fake_pairs(baseline_quality, candidate_quality, sample_count)
    reservation = budget.reserve(1_000_000)
    candidate_hash = _content_hash(candidate, "candidate")
    trial = Trial(
        trial_id="t1",
        experiment_id="e1",
        candidate_hash=candidate_hash,
        task_revision="r1",
        attempt=1,
        idempotency_key=f"e1:{candidate_hash}:r1:1",
    )
    trial.status = TrialStatus.RESERVED
    trial.reserved_cost = 1_000_000

    actual_cost = 500_000 if cost_known else None
    result = runner.run(trial.idempotency_key, lambda: (EvaluationEvidence(tuple(pairs)), actual_cost))
    trial.status = TrialStatus.SUCCEEDED
    trial.actual_cost = result.cost_micro_usd
    if cost_known:
        budget.settle(reservation, result.cost_micro_usd)
    else:
        budget.hold_unknown(reservation)

    gate = evaluate_gate(
        policy,
        paired_outcomes=pairs,
        sample_count=sample_count,
        cost_known=cost_known,
        baseline_cost=CostBreakdown(
            target_agent=600_000,
            candidate_generation=NOT_APPLICABLE,
            reflection=NOT_APPLICABLE,
            judge=NOT_APPLICABLE,
            retries=NOT_APPLICABLE,
            local_compute=NOT_APPLICABLE,
        ),
        candidate_cost=result.cost_breakdown,
    )
    if gate.status is not GateStatus.PASS:
        return FakeExperimentResult(gate=gate, deployment=deployment, promoted_hash=None, rolled_back_to=None)

    deployment.promote(candidate_hash, candidate_hash, expected_generation=deployment.generation)
    promoted = deployment.active_hash

    # Simulate a regression and roll back to the previous healthy version.
    deployment.rollback()
    return FakeExperimentResult(gate=gate, deployment=deployment, promoted_hash=promoted, rolled_back_to=deployment.active_hash)


def build_experiment_runner(store, experiment_id: str, runner=None, optimizer=None) -> ExperimentRunner:
    """Assemble concrete fake adapters at the bootstrap boundary."""

    spec = store.get_experiment(experiment_id)
    if spec is None:
        raise KeyError(f"unknown experiment {experiment_id}")
    if runner is None:
        output = spec.get("candidate_outcomes")
        if spec.get("paired_outcomes") is not None:
            output = EvaluationEvidence(
                tuple(
                    PairedTaskOutcome(**pair) if isinstance(pair, dict) else pair
                    for pair in spec["paired_outcomes"]
                )
            )
        cost = spec.get("candidate_cost")
        if cost is None:
            if spec.get("cost_known", True):
                cost = CostBreakdown(
                    target_agent=500_000,
                    candidate_generation=NOT_APPLICABLE,
                    reflection=NOT_APPLICABLE,
                    judge=NOT_APPLICABLE,
                    retries=NOT_APPLICABLE,
                    local_compute=NOT_APPLICABLE,
                )
            else:
                cost = CostBreakdown()
        elif isinstance(cost, dict):
            if set(cost) != set(CostBreakdown.__dataclass_fields__):
                raise ValueError("cost breakdown must explicitly cover every category")
            cost = CostBreakdown(**cost)
        scripted = ExecutionResult(output=output, cost_breakdown=cost)
        runner = FakeRunner(default_result=scripted)
    return ExperimentRunner(
        store=store,
        runner=runner,
        evaluator=PairedEvaluator(),
        optimizer=optimizer,
        budget=store,
        registry=store,
        events=store,
    )