"""Bounded recovery at the actual execution layer, with permission enforcement.

The executor wraps a real tool invocation: it checks availability BEFORE
running (an unavailable tool never degrades to host execution), bounds
repairs at five, stops after two identical failures, and treats truncated
or invalid-argument output as failures.
"""

import pytest

from optimizer_platform.modules.reasoning.execution import (
    BoundedRecoveryExecutor,
    ExecutionBlocked,
)
from optimizer_platform.modules.reasoning.recovery import RecoveryAction
from optimizer_platform.modules.reasoning.tools import ToolAvailability

FULL = ToolAvailability(python_reason=True, shell=True, mcp=True, memory=True)
NONE = ToolAvailability()


class Boom(Exception):
    """Stand-in for an arbitrary tool failure."""


def test_unavailable_tool_never_executes():
    calls = []
    ex = BoundedRecoveryExecutor(NONE)
    with pytest.raises(ExecutionBlocked):
        ex.run("python_reason", {}, lambda: calls.append(1) or "ok")
    assert calls == []


def test_transient_failure_then_success():
    outcomes = [{"error": "boom-1"}, "done"]

    def call():
        item = outcomes.pop(0)
        if isinstance(item, dict):
            raise Boom(item["error"])
        return item

    ex = BoundedRecoveryExecutor(FULL)
    result = ex.run("shell", {}, call)
    assert result.ok
    assert result.output == "done"
    assert result.attempts == 2


def test_two_identical_failures_stop():
    calls = []

    def call():
        calls.append(1)
        raise Boom("same")

    ex = BoundedRecoveryExecutor(FULL)
    result = ex.run("shell", {}, call)
    assert not result.ok
    assert result.stopped is RecoveryAction.STOP_IDENTICAL
    assert len(calls) == 2


def test_distinct_failures_stop_at_repair_bound():
    calls = []

    def call():
        calls.append(1)
        raise Boom(f"distinct-{len(calls)}")

    ex = BoundedRecoveryExecutor(FULL)
    result = ex.run("shell", {}, call)
    assert not result.ok
    assert result.stopped is RecoveryAction.STOP_BUDGET
    assert len(calls) <= 6


def test_mixed_type_args_signature_is_safe():
    ex = BoundedRecoveryExecutor(FULL)

    def fail():
        raise Boom("x")

    result = ex.run("shell", {"a": 1, "b": "text", "c": [1, 2]}, fail)
    assert not result.ok


def test_failure_text_is_secret_redacted():
    ex = BoundedRecoveryExecutor(FULL)

    def fail():
        raise Boom("auth failed token=hunter2-abc123")  # gitleaks:allow - redaction fixture

    result = ex.run("shell", {}, fail)
    assert not result.ok
    assert "hunter2-abc123" not in result.output
    assert "[redacted]" in result.output


def test_truncated_output_counts_as_failure():
    outcomes = ["prefix [truncated] tail", "clean"]

    def call():
        return outcomes.pop(0)

    ex = BoundedRecoveryExecutor(FULL)
    result = ex.run("shell", {}, call)
    assert result.ok
    assert result.output == "clean"
    assert result.attempts == 2


def test_marked_unsafe_stops_without_calling():
    ex = BoundedRecoveryExecutor(FULL)
    from optimizer_platform.modules.reasoning.recovery import mark_unsafe

    mark_unsafe(ex.state)
    with pytest.raises(ExecutionBlocked):
        ex.run("shell", {}, lambda: "never")
