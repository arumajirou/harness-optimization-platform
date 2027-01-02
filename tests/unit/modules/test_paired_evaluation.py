import math

import pytest

from optimizer_platform.contracts.evaluation import PairedTaskOutcome
from optimizer_platform.contracts.execution import NOT_APPLICABLE, CostBreakdown
from optimizer_platform.modules.evaluation.domain import (
    GatePolicy,
    GateStatus,
    evaluate_gate,
)


def _pairs(baseline, candidate):
    return [
        PairedTaskOutcome(
            str(index),
            b,
            c,
            task_revision="r1",
            baseline_verifier_success=bool(b),
            candidate_verifier_success=bool(c),
        )
        for index, (b, c) in enumerate(zip(baseline, candidate))
    ]


def _cost(target):
    return CostBreakdown(
        target_agent=target,
        candidate_generation=NOT_APPLICABLE,
        reflection=NOT_APPLICABLE,
        judge=NOT_APPLICABLE,
        retries=NOT_APPLICABLE,
        local_compute=NOT_APPLICABLE,
    )


def _policy(**overrides):
    values = {
        "quality_floor": 0.8,
        "tolerance": 0.2,
        "min_samples": 5,
        "confidence_level": 0.95,
        "min_cost_reduction": 0.1,
    }
    values.update(overrides)
    return GatePolicy(**values)


def test_paired_non_inferiority_accepts_with_cost_improvement():
    result = evaluate_gate(
        _policy(),
        paired_outcomes=_pairs([1] * 20, [1] * 19 + [0]),
        baseline_cost=_cost(1_000_000),
        candidate_cost=_cost(400_000),
    )
    assert result.status is GateStatus.PASS
    assert result.confidence_bound is not None


def test_paired_non_inferiority_rejects_regression_even_when_cheaper():
    result = evaluate_gate(
        _policy(tolerance=0.0),
        paired_outcomes=_pairs([1] * 20, [1] * 19 + [0]),
        baseline_cost=_cost(1_000_000),
        candidate_cost=_cost(1),
    )
    assert result.status is GateStatus.FAIL
    assert "quality_regression" in result.reasons


def test_aggregate_scores_alone_cannot_pass():
    result = evaluate_gate(
        _policy(),
        baseline_quality=0.9,
        candidate_quality=0.95,
        sample_count=20,
        cost_known=True,
    )
    assert result.status is GateStatus.INCONCLUSIVE
    assert "paired_evidence_required" in result.reasons


def test_invalid_and_non_finite_quality_evidence_is_held():
    for bad in (math.nan, math.inf, -0.1, 1.1, None):
        result = evaluate_gate(
            _policy(),
            paired_outcomes=[PairedTaskOutcome("t", bad, 1)],
            baseline_cost=_cost(100),
            candidate_cost=_cost(50),
        )
        assert result.status is GateStatus.INCONCLUSIVE
        assert "invalid_quality_evidence" in result.reasons


def test_insufficient_paired_samples_are_inconclusive():
    result = evaluate_gate(
        _policy(min_samples=5),
        paired_outcomes=_pairs([1, 1], [1, 1]),
        baseline_cost=_cost(100),
        candidate_cost=_cost(50),
    )
    assert result.status is GateStatus.INCONCLUSIVE
    assert "insufficient_samples" in result.reasons


def test_unknown_cost_and_missing_cost_improvement_block_pass():
    unknown = evaluate_gate(
        _policy(),
        paired_outcomes=_pairs([1] * 5, [1] * 5),
        baseline_cost=_cost(100),
        candidate_cost=CostBreakdown(target_agent=None),
    )
    assert unknown.status is GateStatus.INCONCLUSIVE
    assert "unknown_cost" in unknown.reasons

    equal = evaluate_gate(
        _policy(min_cost_reduction=0.0),
        paired_outcomes=_pairs(
            [0.99 if index % 2 == 0 else 1 for index in range(5)], [1] * 5
        ),
        baseline_cost=_cost(100),
        candidate_cost=_cost(100),
    )
    assert equal.status is GateStatus.FAIL
    assert "cost_improvement_required" in equal.reasons


def test_policy_values_are_validated():
    for overrides in (
        {"quality_floor": math.nan},
        {"tolerance": -0.1},
        {"min_samples": 0},
        {"confidence_level": 1.0},
    ):
        with pytest.raises(ValueError):
            _policy(**overrides)


def test_confidence_bound_uses_student_t_for_small_samples():
    result = evaluate_gate(
        GatePolicy(
            quality_floor=0.0,
            tolerance=0.0,
            min_samples=2,
            confidence_level=0.95,
            min_cost_reduction=0.0,
        ),
        paired_outcomes=[
            PairedTaskOutcome(
                "a",
                0.5,
                0.6,
                task_revision="r1",
                baseline_verifier_success=True,
                candidate_verifier_success=True,
            ),
            PairedTaskOutcome(
                "b",
                0.5,
                0.7,
                task_revision="r1",
                baseline_verifier_success=True,
                candidate_verifier_success=True,
            ),
        ],
        baseline_cost=_cost(100),
        candidate_cost=_cost(50),
    )
    # For two paired differences (0.1, 0.2), df=1 and t(0.95)=6.3137515.
    assert result.confidence_bound == pytest.approx(-0.165687575733752)
    assert "quality_regression" in result.reasons
    assert result.status is GateStatus.FAIL
