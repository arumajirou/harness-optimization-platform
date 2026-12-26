import pytest

from optimizer_platform.contracts.execution import CostBreakdown
from optimizer_platform.modules.experiments.domain import Budget, BudgetError


def test_unknown_cost_is_not_zero():
    breakdown = CostBreakdown(target_agent=100, judge=None)
    assert breakdown.total() is None
    assert breakdown.has_unknown()


def test_settlement_may_exceed_reservation_within_total_limit():
    budget = Budget(limit_micro_usd=1_000)
    reservation = budget.reserve(100)
    budget.settle(reservation, 150)
    assert budget.settled_total == 150
    assert budget.reserved_total == 0


def test_settlement_over_total_limit_preserves_reservation():
    budget = Budget(limit_micro_usd=100)
    first = budget.reserve(80)
    second = budget.reserve(20)
    with pytest.raises(BudgetError):
        budget.settle(first, 90)
    assert budget.settled_total == 0
    assert budget.reserved_total == 100
    assert set(budget.snapshot("e")["open_reservations"]) == {first, second}


def test_unknown_settlement_keeps_reservation_open():
    budget = Budget(limit_micro_usd=100)
    reservation = budget.reserve(60)
    budget.settle(reservation, None)
    assert budget.settled_total == 0
    assert budget.reserved_total == 60
    assert reservation in budget.snapshot("e")["unknown_reservations"]
