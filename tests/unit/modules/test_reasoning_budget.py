"""Adaptive thinking budget: candidates, initial selection, transitions."""

from optimizer_platform.modules.reasoning.budget import (
    CANDIDATES,
    BudgetPolicy,
    difficulty_map,
)
from optimizer_platform.modules.reasoning.router import ReasoningMode


def test_candidates_match_spec():
    assert CANDIDATES == [512, 1024, 2048, 4096, 8192, 12272]


def test_initial_budget_per_mode():
    policy = BudgetPolicy()
    assert policy.initial(ReasoningMode.NATIVE_SIMPLE) == 512
    assert policy.initial(ReasoningMode.PYTHON) == 1024
    assert policy.initial(ReasoningMode.HYBRID) == 4096
    assert policy.initial(ReasoningMode.NATIVE_DEEP) == 12272


def test_initial_budget_respects_remaining_token_budget():
    policy = BudgetPolicy()
    # remaining budget smaller than the mode's default -> clamp down to a candidate
    b = policy.initial(ReasoningMode.NATIVE_DEEP, remaining_tokens=1500)
    assert b <= 1500
    assert b in CANDIDATES


def test_escalate_on_failure():
    policy = BudgetPolicy()
    assert policy.escalate(512) == 1024
    assert policy.escalate(12272) == 12272  # capped at top candidate


def test_deescalate_on_success():
    policy = BudgetPolicy()
    assert policy.deescalate(4096) == 2048
    assert policy.deescalate(512) == 512  # floored at bottom candidate


def test_difficulty_map_covers_all_modes():
    m = difficulty_map()
    assert set(m) == set(ReasoningMode)
    for v in m.values():
        assert v in CANDIDATES


def test_no_conflicting_controller():
    # The policy is a proposal layer; it must not claim to override the
    # thinking-depth plugin state machine. Documented via a flag.
    policy = BudgetPolicy()
    assert policy.overrides_plugin is False
