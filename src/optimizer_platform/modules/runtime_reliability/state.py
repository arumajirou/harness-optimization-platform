"""C6 — Recovery Supervisor state machine. Forbidden transitions raise."""
from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable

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


class RecoveryApprovalAuthority:
    """Single-use approvals delegated to an authenticated operator boundary."""

    def __init__(
        self,
        authenticate: Callable[[str, str], bool],
        clock: Callable[[], float] = time.monotonic,
        ttl_s: float = 60.0,
    ) -> None:
        if not callable(authenticate):
            raise TypeError("an operator authenticator is required")
        if ttl_s <= 0:
            raise ValueError("approval ttl_s must be positive")
        self._lock = threading.Lock()
        self._tokens: dict[str, tuple[str, str, str, str, float]] = {}
        self._authenticate = authenticate
        self._clock = clock
        self._ttl_s = ttl_s

    def issue(self, approved_by: str, reason: str) -> str:
        if not approved_by.strip() or not reason.strip():
            raise ValueError("operator approval requires an actor and reason")
        if not self._authenticate(approved_by, reason):
            raise PermissionError("operator approval was not authenticated")
        token = uuid.uuid4().hex
        with self._lock:
            self._tokens[token] = (
                approved_by, reason, "BLOCKED", "RECOVERING", self._clock() + self._ttl_s
            )
        return token

    def consume(self, token: str, source: str, target: str) -> bool:
        with self._lock:
            approval = self._tokens.pop(token, None)
        return bool(
            approval is not None
            and approval[2:4] == (source, target)
            and self._clock() <= approval[4]
        )


class RecoveryStateMachine:
    def __init__(self, approval_authority: RecoveryApprovalAuthority | None = None) -> None:
        self.state = "STARTING"
        self.approval_authority = approval_authority

    def transition(self, to: str, approval_token: str | None = None) -> None:
        if to not in ALLOWED.get(self.state, set()):
            raise IllegalTransition(f"{self.state} -> {to} is forbidden")
        if self.state == "BLOCKED" and to == "RECOVERING":
            authority = self.approval_authority
            if authority is None or approval_token is None or not authority.consume(
                approval_token, self.state, to
            ):
                raise IllegalTransition("BLOCKED -> RECOVERING requires a valid one-time operator approval")
        self.state = to
