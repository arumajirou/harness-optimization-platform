"""Bounded automatic recovery: max 5 repairs, stop after 2 identical failures."""

from optimizer_platform.modules.reasoning.recovery import (
    RecoveryAction,
    RecoveryState,
    record_failure,
    record_success,
)

MAX_REPAIRS = 5
IDENTICAL_STOP = 2


def test_first_failure_allows_retry():
    state = RecoveryState()
    action = record_failure(state, signature="pytest:E123")
    assert action is RecoveryAction.RETRY
    assert state.repairs == 1


def test_second_identical_failure_stops():
    state = RecoveryState()
    record_failure(state, signature="pytest:E123")
    action = record_failure(state, signature="pytest:E123")
    assert action is RecoveryAction.STOP_IDENTICAL
    assert state.identical_count == 2


def test_different_failures_keep_retrying():
    state = RecoveryState()
    record_failure(state, signature="pytest:E1")
    action = record_failure(state, signature="pytest:E2")
    assert action is RecoveryAction.RETRY


def test_max_repairs_stops():
    state = RecoveryState()
    for i in range(MAX_REPAIRS):
        action = record_failure(state, signature=f"err{i}")
    assert action is RecoveryAction.RETRY  # 5th repair still allowed
    action = record_failure(state, signature="err6")
    assert action is RecoveryAction.STOP_BUDGET
    assert state.repairs == MAX_REPAIRS


def test_success_resets_identical_count():
    state = RecoveryState()
    record_failure(state, signature="pytest:E1")
    record_success(state)
    action = record_failure(state, signature="pytest:E1")
    assert action is RecoveryAction.RETRY  # identical_count reset to 1


def test_truncated_output_detected():
    from optimizer_platform.modules.reasoning.recovery import detect_truncation

    assert detect_truncation("...[truncated]")
    assert not detect_truncation("normal output")


def test_invalid_arguments_detected():
    from optimizer_platform.modules.reasoning.recovery import detect_invalid_arguments

    assert detect_invalid_arguments("Invalid arguments for tool")
    assert not detect_invalid_arguments("ok")
