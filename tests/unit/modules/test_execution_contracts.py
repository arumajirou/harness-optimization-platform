import pytest

from optimizer_platform.contracts.execution import (
    NOT_APPLICABLE,
    CostBreakdown,
    ExecutionRequest,
    ExecutionResult,
)
from optimizer_platform.integrations.fakes import FakeRunner


def test_uncertain_execution_and_billing_require_reconciliation():
    result = ExecutionResult(
        config_hash="h",
        task_revision="r1",
        environment_revision="e1",
        terminal_status="FAILED",
        cost_breakdown=CostBreakdown(target_agent=None),
        execution_state="UNCERTAIN",
        billing_state="UNKNOWN",
    )
    assert result.requires_reconciliation
    assert result.cost_micro_usd is None
    assert not result.is_terminal()


def test_execution_result_default_cost_is_unknown_not_free():
    result = ExecutionResult()
    assert result.cost_micro_usd is None
    assert result.requires_reconciliation


def test_runner_preserves_reservation_reference_for_recovery():
    request = ExecutionRequest(
        config_hash="h",
        task_revision="r1",
        environment_revision="e1",
        idempotency_key="k",
        reservation_id="reservation-1",
    )
    result = FakeRunner(default_result=ExecutionResult()).run(request)
    assert getattr(result, "reservation_id", None) == "reservation-1"


def test_cost_breakdown_rejects_negative_or_non_integer_values():
    with pytest.raises(ValueError):
        CostBreakdown(target_agent=-1)
    with pytest.raises(ValueError):
        CostBreakdown(judge=1.5)


def test_from_total_leaves_omitted_cost_categories_unknown():
    breakdown = CostBreakdown.from_total(100)

    assert breakdown.target_agent == 100
    assert breakdown.unknown_categories == (
        "candidate_generation",
        "reflection",
        "judge",
        "retries",
        "local_compute",
    )
    assert breakdown.has_unknown()
    assert breakdown.total() is None
