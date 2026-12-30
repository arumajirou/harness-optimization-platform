import pytest

from optimizer_platform.contracts.candidate import CandidateVersion
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.execution import NOT_APPLICABLE, CostBreakdown
from optimizer_platform.integrations.fakes import FakeOptimizerA, FakeOptimizerB
from optimizer_platform.modules.optimization.application import ComposedOptimizer
from optimizer_platform.modules.optimization.domain import compose_candidate


def test_composed_optimizer_evaluates_complete_final_configuration():
    parent = CandidateVersion(config={"model_ref": "m", "prompt_ref": "p"})
    first = FakeOptimizerA(options=[{"prompt_ref": "p2"}], feedback=[1])
    second = FakeOptimizerB(options=[{"reasoning_policy": {"budget": 3}}], feedback=[1])
    composed = ComposedOptimizer([first, second])
    proposal = composed.ask(parent, {})
    final = compose_candidate(parent, proposal)
    assert final.parent_hash == parent.hash
    assert final.to_payload()["prompt_ref"] == "p2"
    assert final.to_payload()["reasoning_policy"]["budget"] == 3
    assert final.hash != parent.hash
    composed.tell(proposal, EvaluationReport(quality=1.0, gate_status="PASS"))
    assert len(first.reports) == 1
    assert len(second.reports) == 1


def test_composed_optimizer_declares_complete_zero_cost_for_fake_optimizers():
    parent = CandidateVersion(config={"model_ref": "m", "prompt_ref": "p"})
    composed = ComposedOptimizer(
        [
            FakeOptimizerA(options=[{"prompt_ref": "p2"}], feedback=[1]),
            FakeOptimizerB(options=[{"reasoning_policy": {"budget": 3}}], feedback=[1]),
        ]
    )
    proposal = composed.ask(parent, {})
    assert proposal.cost_breakdown is not None
    assert proposal.cost_breakdown.total() == 0
    assert not proposal.cost_breakdown.has_unknown()


def test_composed_optimizer_merges_cost_categories_without_hiding_unknown():
    parent = CandidateVersion(config={"model_ref": "m", "prompt_ref": "p"})
    first = FakeOptimizerA(
        options=[{"prompt_ref": "p2"}],
        feedback=[1],
        cost_breakdown=CostBreakdown(
            target_agent=100,
            candidate_generation=NOT_APPLICABLE,
            reflection=NOT_APPLICABLE,
            judge=NOT_APPLICABLE,
            retries=NOT_APPLICABLE,
            local_compute=NOT_APPLICABLE,
        ),
    )
    second = FakeOptimizerB(
        options=[{"reasoning_policy": {"budget": 3}}],
        feedback=[1],
        cost_breakdown=CostBreakdown(
            target_agent=50,
            candidate_generation=20,
            reflection=NOT_APPLICABLE,
            judge=NOT_APPLICABLE,
            retries=NOT_APPLICABLE,
            local_compute=NOT_APPLICABLE,
        ),
    )
    proposal = ComposedOptimizer([first, second]).ask(parent, {})
    assert proposal.cost_breakdown.total() == 170
    assert proposal.cost_breakdown.candidate_generation == 20

    unknown = FakeOptimizerA(
        options=[{"prompt_ref": "p3"}],
        feedback=[1],
        cost_breakdown=CostBreakdown(target_agent=0),
    )
    held = ComposedOptimizer([unknown]).ask(parent, {})
    assert held.cost_breakdown.has_unknown()
    assert held.cost_breakdown.total() is None


def test_composed_optimizer_validates_budget_allocation_and_field_ownership() -> None:
    first = FakeOptimizerA(options=[{"prompt_ref": "p2"}], feedback=[1])
    second = FakeOptimizerB(options=[{"reasoning_policy": {"budget": 3}}], feedback=[1])
    composed = ComposedOptimizer(
        [first, second],
        budget_allocations={"fake_optimizer_a": 100, "fake_optimizer_b": 200},
        require_disjoint_fields=True,
    )
    assert composed.budget_allocations == {
        "fake_optimizer_a": 100,
        "fake_optimizer_b": 200,
    }
    assert composed.editable_fields == ("prompt_ref", "reasoning_policy")

    with pytest.raises(ValueError, match="allocation"):
        ComposedOptimizer([first], budget_allocations={"fake_optimizer_a": 0})
    with pytest.raises(ValueError, match="overlap"):
        ComposedOptimizer(
            [first, FakeOptimizerB(options=[{"prompt_ref": "p3"}], feedback=[1])],
            budget_allocations={"fake_optimizer_a": 100, "fake_optimizer_b": 100},
            require_disjoint_fields=True,
        )
