"""State machine: PR#69 C6 pattern (PR69_INTEGRATION_PLAN.md §5/§6).

Twelve states with an explicit legal-transition table; anything else raises
IllegalTransition. State survives persistence via to_dict/from_state.
"""

from __future__ import annotations

from typing import Any

STATES: tuple[str, ...] = (
    "IDLE",
    "LOADING",
    "READY",
    "RESIDENT",
    "DRAINING",
    "UNLOADING",
    "UNLOADED",
    "FAILED",
    "RECOVERING",
    "BLOCKED",
    "MAINTENANCE",
    "SHUTDOWN",
)

_TRANSITIONS: dict[str, set[str]] = {
    "IDLE": {"LOADING", "MAINTENANCE", "SHUTDOWN"},
    "LOADING": {"READY", "FAILED", "BLOCKED"},
    "READY": {"RESIDENT", "DRAINING", "FAILED", "BLOCKED"},
    "RESIDENT": {"DRAINING", "FAILED", "BLOCKED"},
    "DRAINING": {"UNLOADING", "FAILED", "BLOCKED"},
    "UNLOADING": {"UNLOADED", "FAILED", "BLOCKED"},
    "UNLOADED": {"LOADING", "FAILED", "BLOCKED"},
    "FAILED": {"RECOVERING", "BLOCKED"},
    "RECOVERING": {"IDLE", "BLOCKED"},
    "BLOCKED": set(),  # operator gate only; no automatic exit
    "MAINTENANCE": {"IDLE", "FAILED"},
    "SHUTDOWN": set(),
}


class IllegalTransition(Exception):
    """Raised when a transition is not in the legal table."""


class RecoveryStateMachine:
    def __init__(self) -> None:
        self.state = "IDLE"

    def transition(self, to: str) -> None:
        if to not in _TRANSITIONS[self.state]:
            raise IllegalTransition(f"{self.state} -> {to} is not a legal transition")
        self.state = to

    def reset(self) -> None:
        self.state = "IDLE"

    def to_dict(self) -> dict[str, Any]:
        return {"state": self.state}

    @classmethod
    def from_state(cls, data: dict[str, Any]) -> "RecoveryStateMachine":
        sm = cls()
        sm.state = data["state"]
        return sm