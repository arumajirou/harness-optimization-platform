"""Bounded recovery at the actual execution layer.

`BoundedRecoveryExecutor` wraps a real tool invocation. It is the layer that
turns the recovery rules from a proposed decision into executed behaviour:

- availability and permission are checked BEFORE any execution, so an
  unavailable tool never degrades to arbitrary host execution;
- repairs are bounded at MAX_REPAIRS (five) per task;
- two identical failures stop the task (STOP_IDENTICAL);
- truncated output and invalid-argument markers count as failures;
- once marked unsafe, every further run stops without calling the tool.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .memory import _strip
from .recovery import (
    RecoveryAction,
    RecoveryState,
    detect_invalid_arguments,
    detect_truncation,
    record_failure,
    record_success,
)
from .tools import ToolAvailability


class ExecutionBlocked(Exception):
    """Raised when execution must not happen: tool unavailable/unknown, or the
    task is already marked unsafe. Never falls back to another execution path."""


@dataclass(frozen=True)
class ExecutionResult:
    ok: bool
    output: str
    attempts: int
    stopped: RecoveryAction | None = None


class BoundedRecoveryExecutor:
    def __init__(self, availability: ToolAvailability):
        self.availability = availability
        self.state = RecoveryState()

    def run(self, tool: str, args: dict, call: Callable[[], str]) -> ExecutionResult:
        if not getattr(self.availability, tool, False):
            raise ExecutionBlocked(
                f"tool {tool!r} is unavailable or unknown; execution refused"
            )
        if self.state.unsafe:
            raise ExecutionBlocked("task is marked unsafe; execution refused")
        attempts = 0
        while True:
            attempts += 1
            signature = f"{tool}:{sorted(args, key=str)}:"
            try:
                output = call()
            except Exception as exc:  # noqa: BLE001 - bounded recovery must observe any tool failure
                text = _strip(str(exc))
                action = record_failure(
                    self.state, f"{signature}{type(exc).__name__}:{text}"
                )
                if action is not RecoveryAction.RETRY:
                    return ExecutionResult(False, text, attempts, action)
                continue
            if detect_truncation(output) or detect_invalid_arguments(output):
                action = record_failure(self.state, f"{signature}output:invalid")
                if action is not RecoveryAction.RETRY:
                    return ExecutionResult(False, output, attempts, action)
                continue
            record_success(self.state)
            return ExecutionResult(True, output, attempts)
