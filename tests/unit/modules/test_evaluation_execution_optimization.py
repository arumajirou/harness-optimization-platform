import pytest

from optimizer_platform.contracts.evaluation import PairedTaskOutcome
from optimizer_platform.contracts.execution import NOT_APPLICABLE, CostBreakdown
from optimizer_platform.integrations.fakes import FakeRunner
from optimizer_platform.modules.evaluation.domain import (
    GatePolicy,
    GateStatus,
    evaluate_gate,
)
from optimizer_platform.modules.optimization.domain import (
    CandidateProposal,
    ProposalRejected,
)
from optimizer_platform.modules.tasks.domain import TaskSnapshot, visible_to_optimizer


def _pair(index, baseline, candidate):
    return PairedTaskOutcome(
        str(index),
        baseline,
        candidate,
        task_revision="r1",
        baseline_verifier_success=True,
        candidate_verifier_success=True,
    )


def _cost(target):
    return CostBreakdown(
        target_agent=target,
        candidate_generation=NOT_APPLICABLE,
        reflection=NOT_APPLICABLE,
        judge=NOT_APPLICABLE,
        retries=NOT_APPLICABLE,
        local_compute=NOT_APPLICABLE,
    )


# TDD 5: quality regression blocks promotion
def test_quality_regression_blocks():
    result = evaluate_gate(
        GatePolicy(quality_floor=0.5, tolerance=0.0, min_samples=5),
        paired_outcomes=[_pair(i, 1.0, 0.7 - 0.01 * (i % 3)) for i in range(10)],
        baseline_cost=_cost(100),
        candidate_cost=_cost(50),
    )
    assert result.status is GateStatus.FAIL
    assert "quality_regression" in result.reasons


# TDD 6: insufficient evidence holds
def test_insufficient_evidence_holds():
    result = evaluate_gate(
        GatePolicy(quality_floor=0.5, tolerance=0.0, min_samples=10),
        paired_outcomes=[_pair(i, 0.9 + 0.01 * i, 0.95 - 0.01 * i) for i in range(3)],
        baseline_cost=_cost(100),
        candidate_cost=CostBreakdown(target_agent=None),
        cost_known=False,
    )
    assert result.status is GateStatus.INCONCLUSIVE
    assert set(result.reasons) == {"insufficient_samples", "unknown_cost"}


# TDD 4: resume skips completed trials
def test_resume_skips_completed():
    runner = FakeRunner()
    calls = []

    def work():
        calls.append(1)
        return ("ok", 100)

    r1 = runner.run("key-1", work)
    r2 = runner.run("key-1", work)
    assert r1 is r2
    assert len(calls) == 1
    assert runner.call_count == 1


# TDD 12: hidden tests not exposed to optimizer
def test_hidden_tests_not_exposed():
    test_task = TaskSnapshot("t1", "r1", "test", "in", "ver", "env")
    train_task = TaskSnapshot("t2", "r1", "train", "in", "ver", "env")
    assert not visible_to_optimizer(test_task)
    assert visible_to_optimizer(train_task)


# TDD 13: optimizer cannot edit gate/protected fields
def test_optimizer_cannot_edit_gate():
    with pytest.raises(ProposalRejected):
        CandidateProposal.from_dict({"model_ref": "m", "quality_floor": 0.1})
    with pytest.raises(ProposalRejected):
        CandidateProposal.from_dict({"model_ref": "m", "hidden_tests": "leak"})
    ok = CandidateProposal.from_dict({"model_ref": "m", "retry_policy": {"max": 2}})
    assert ok.to_payload()["retry_policy"] == {"max": 2}
