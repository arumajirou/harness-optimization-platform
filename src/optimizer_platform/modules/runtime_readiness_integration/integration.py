"""Runtime readiness / generation / failure-recovery / observability
(Campaign v4 §9/§10).

- ReadinessGate: readiness is bound to model id + generation + lease holder;
  health of a different model never counts; a model id is not permitted to
  serve before its load completed.
- FailureRecovery: on failure, revalidate the previous pin's readiness and
  lease before restoring; bounded attempts; lease-authority change escalates.
- ObsLog: structured events with caller-injected monotonic clock; secret-like
  keys/values rejected; existing log timestamp gaps are never fabricated.

Pure domain logic: no SDK, DB, GPU or network dependencies.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

__all__ = [
    "FailureRecovery",
    "ObsLog",
    "ReadinessEvent",
    "ReadinessGate",
    "RecoveryOutcome",
    "RecoveryResult",
]

_FORBIDDEN_KEYS = frozenset({"api_key", "token", "secret", "password", "credential"})
_SECRET_VALUE = re.compile(r"sk-[A-Za-z0-9]|Bearer\s+[A-Za-z0-9]")


@dataclass(frozen=True)
class ReadinessEvent:
    model_id: str
    generation: int
    lease_holder: str
    ready: bool


class ReadinessGate:
    """Model-id-bound, generation-bound readiness with lease binding."""

    def __init__(self, clock: Callable[[], int] | None = None) -> None:
        self._lock = threading.RLock()
        self._clock = clock or (lambda: 0)
        self._events: dict[str, list[tuple[int, ReadinessEvent]]] = {}

    def record(self, event: ReadinessEvent) -> None:
        with self._lock:
            self._events.setdefault(event.model_id, []).append((self._clock(), event))

    def _latest(self, model_id: str) -> ReadinessEvent | None:
        events = self._events.get(model_id)
        return events[-1][1] if events else None

    def is_ready(self, model_id: str, generation: int, lease_holder: str) -> bool:
        with self._lock:
            latest = self._latest(model_id)
            return bool(
                latest
                and latest.ready
                and latest.generation == generation
                and latest.lease_holder == lease_holder
            )

    def can_serve(self, model_id: str, generation: int) -> bool:
        """A model id may serve only after its load completed (ready event)."""
        with self._lock:
            latest = self._latest(model_id)
            return bool(latest and latest.ready and latest.generation == generation)


class RecoveryOutcome(Enum):
    RESTORED = "restored"
    ESCALATED = "escalated"


@dataclass(frozen=True)
class RecoveryResult:
    outcome: RecoveryOutcome
    attempts_used: int
    reason: str


class FailureRecovery:
    """Restore the previous pin only after revalidating old readiness + lease."""

    def __init__(
        self,
        gate: ReadinessGate,
        clock: Callable[[], int] | None = None,
        max_recovery_attempts: int = 3,
    ) -> None:
        self._gate = gate
        self._clock = clock or (lambda: 0)
        self._max = max_recovery_attempts

    def on_failure(
        self,
        session_id: str,
        previous_pin: str,
        previous_generation: int,
        failed_model_id: str,
        current_lease_holder: str,
    ) -> RecoveryResult:
        latest = self._gate._latest(previous_pin)
        if latest is not None and latest.lease_holder != current_lease_holder:
            return RecoveryResult(
                RecoveryOutcome.ESCALATED,
                0,
                f"lease holder mismatch for {previous_pin}: recorded={latest.lease_holder} "
                f"current={current_lease_holder}",
            )
        for attempt in range(1, self._max + 1):
            self._clock()
            if self._gate.is_ready(
                previous_pin, previous_generation, current_lease_holder
            ):
                return RecoveryResult(
                    RecoveryOutcome.RESTORED,
                    attempt,
                    f"previous pin {previous_pin} revalidated (gen={previous_generation}, "
                    f"lease={current_lease_holder}) after {failed_model_id} failure",
                )
        return RecoveryResult(
            RecoveryOutcome.ESCALATED,
            self._max,
            f"old model {previous_pin} not ready after {self._max} recovery attempts",
        )


class ObsLog:
    """Append-only structured log; rejects secret-like keys and values."""

    def __init__(self, clock: Callable[[], int] | None = None) -> None:
        self._lock = threading.RLock()
        self._clock = clock or (lambda: 0)
        self._entries: list[dict[str, object]] = []

    def record(self, **fields: object) -> None:
        for key in fields:
            if key in _FORBIDDEN_KEYS:
                raise ValueError(f"secret-like field rejected: {key}")
        for key, value in fields.items():
            if isinstance(value, str) and _SECRET_VALUE.search(value):
                raise ValueError(f"secret-like value rejected for field: {key}")
        with self._lock:
            self._entries.append({"ts": self._clock(), **fields})

    def entries(self) -> list[dict[str, object]]:
        with self._lock:
            return list(self._entries)
