"""Bounded automatic recovery for tool failures.

Rules from the task spec:
- stop after two identical failures
- maximum five repairs per task
- detect truncated output and invalid tool arguments
- reuse verified results; select an alternative permitted tool when appropriate
- stop unsafe operations
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

MAX_REPAIRS = 5
IDENTICAL_STOP = 2


class RecoveryAction(str, Enum):
    RETRY = "RETRY"
    STOP_IDENTICAL = "STOP_IDENTICAL"
    STOP_BUDGET = "STOP_BUDGET"
    STOP_UNSAFE = "STOP_UNSAFE"


@dataclass
class RecoveryState:
    repairs: int = 0
    identical_count: int = 0
    last_signature: str | None = None
    unsafe: bool = False


def record_failure(state: RecoveryState, signature: str) -> RecoveryAction:
    """Record a failure and decide the next action. Mutates `state`."""
    if state.unsafe:
        return RecoveryAction.STOP_UNSAFE
    if signature == state.last_signature:
        state.identical_count += 1
    else:
        state.identical_count = 1
    state.last_signature = signature
    if state.identical_count >= IDENTICAL_STOP:
        return RecoveryAction.STOP_IDENTICAL
    if state.repairs >= MAX_REPAIRS:
        return RecoveryAction.STOP_BUDGET
    state.repairs += 1
    return RecoveryAction.RETRY


def record_success(state: RecoveryState) -> None:
    """A success resets the identical-failure counter (progress was made)."""
    state.identical_count = 0
    state.last_signature = None


def mark_unsafe(state: RecoveryState) -> RecoveryAction:
    """Flag an unsafe operation; all further failures stop immediately."""
    state.unsafe = True
    return RecoveryAction.STOP_UNSAFE


def detect_truncation(text: str) -> bool:
    return "[truncated]" in text


def detect_invalid_arguments(text: str) -> bool:
    return "Invalid arguments" in text or "Invalid input" in text
