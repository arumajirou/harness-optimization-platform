"""C6 — Recovery Supervisor state machine. Forbidden transitions raise."""
from __future__ import annotations

ALLOWED: dict[str, set[str]] = {
    "STARTING": {"READY", "FAILED", "BLOCKED"},
    "READY": {"BUSY", "RECOVERING", "DEGRADED", "FAILED", "BLOCKED"},
    "BUSY": {"DRAINING", "READY", "RECOVERING", "FAILED"},
    "DRAINING": {"UNLOADING", "READY", "FAILED"},
    "UNLOADING": {"UNLOADED", "FAILED"},
    "UNLOADED": {"LOADING", "BLOCKED", "FAILED"},
    "LOADING": {"VERIFYING", "FAILED", "BLOCKED"},
    "VERIFYING": {"READY", "FAILED", "BLOCKED"},
    "RECOVERING": {"VERIFYING", "FAILED", "BLOCKED"},
    "FAILED": {"RECOVERING", "BLOCKED"},
    "BLOCKED": {"RECOVERING"},  # operator-gated only
    "DEGRADED": {"READY", "RECOVERING", "FAILED"},
}


class IllegalTransition(Exception):
    pass


class RecoveryStateMachine:
    def __init__(self) -> None:
        self.state = "STARTING"

    def transition(self, to: str) -> None:
        if to not in ALLOWED.get(self.state, set()):
            raise IllegalTransition(f"{self.state} -> {to} is forbidden")
        self.state = to