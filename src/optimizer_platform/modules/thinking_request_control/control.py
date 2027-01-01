"""Thinking-client request control (Campaign v4 §6).

Suppresses unnecessary background model-switch requests without ever
dropping legitimate ones: only explicitly-attributed background requests
may be suppressed/deferred; foreground and unknown-origin requests are
always admitted (fail-open — never guess, never drop a legitimate 512K
request). Duplicates of a pending request are suppressed; duplicates of
an in-flight request coalesce (single-flight). Deferred requests are
re-drivable after an explicit switch authorization.

Pure domain logic: no SDK, DB, GPU or network dependencies.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

__all__ = [
    "AdmissionDecision",
    "DecisionKind",
    "PinnedIdentity",
    "RequestControl",
    "RequestRecord",
]

_FOREGROUND_ORIGINS = frozenset({"foreground", "unknown"})


@dataclass(frozen=True)
class PinnedIdentity:
    """The model identity a session is pinned to (admission-time)."""

    model_id: str
    context_length: int


@dataclass(frozen=True)
class RequestRecord:
    """One attributed client request. No secret fields are accepted."""

    request_id: str
    session_id: str
    agent_id: str
    model_id: str
    origin: str
    context_length_required: int = 0
    payload_fingerprint: str = ""


class DecisionKind(Enum):
    ADMITTED = "admitted"
    SUPPRESSED_DUPLICATE = "suppressed_duplicate"
    COALESCED = "coalesced"
    DEFERRED_UNAUTHORIZED = "deferred_unauthorized"
    CANCELED = "canceled"
    RETRY_EXHAUSTED = "retry_exhausted"


@dataclass(frozen=True)
class AdmissionDecision:
    request_id: str
    kind: DecisionKind
    reason: str = ""
    coalesced_into: str = ""


@dataclass
class _Entry:
    record: RequestRecord
    status: str  # pending | in_flight | executed | canceled | deferred
    decision: AdmissionDecision


class RequestControl:
    """Admission control for client requests with background suppression."""

    def __init__(
        self,
        pin_provider: Callable[[str], PinnedIdentity | None] | None = None,
        authorization_validator: Callable[[str, str, str, str], bool] | None = None,
        clock: Callable[[], float] = time.monotonic,
        authorization_ttl_s: float = 60.0,
    ) -> None:
        if authorization_ttl_s <= 0:
            raise ValueError("authorization_ttl_s must be positive")
        self._lock = threading.RLock()
        self._pin_provider = pin_provider or (lambda _sid: None)
        self._authorization_validator = authorization_validator
        self._clock = clock
        self._authorization_ttl_s = authorization_ttl_s
        self._entries: dict[str, _Entry] = {}
        self._order: list[str] = []
        self._authorizations: dict[tuple[str, str], float] = {}

    # -- helpers ---------------------------------------------------------------

    @staticmethod
    def _dedup_key(rec: RequestRecord) -> tuple[str, str, int, str]:
        return (
            rec.session_id,
            rec.model_id,
            rec.context_length_required,
            rec.payload_fingerprint,
        )

    def _find_duplicate(self, rec: RequestRecord) -> _Entry | None:
        for rid in self._order:
            entry = self._entries[rid]
            if entry.status in ("pending", "in_flight") and self._dedup_key(
                entry.record
            ) == self._dedup_key(rec):
                return entry
        return None

    def _consume_authorization(self, session_id: str, model_id: str) -> bool:
        expires_at = self._authorizations.pop((session_id, model_id), None)
        return expires_at is not None and self._clock() <= expires_at

    # -- public API ------------------------------------------------------------

    def submit(self, rec: RequestRecord) -> AdmissionDecision:
        with self._lock:
            if rec.request_id in self._entries:
                raise ValueError(f"duplicate request_id {rec.request_id}")
            origin = (
                rec.origin
                if rec.origin in ("foreground", "background", "unknown")
                else "unknown"
            )
            if origin in _FOREGROUND_ORIGINS:
                # fail-open: attribution absent or foreground -> never suppress
                decision = AdmissionDecision(rec.request_id, DecisionKind.ADMITTED)
                status = "pending"
            else:
                dup = self._find_duplicate(rec)
                if dup is not None:
                    kind = (
                        DecisionKind.COALESCED
                        if dup.status == "in_flight"
                        else DecisionKind.SUPPRESSED_DUPLICATE
                    )
                    decision = AdmissionDecision(
                        rec.request_id,
                        kind,
                        reason="duplicate background request",
                        coalesced_into=dup.record.request_id,
                    )
                    status = "coalesced"
                else:
                    pin = self._pin_provider(rec.session_id)
                    mismatch = pin is not None and (
                        rec.model_id != pin.model_id
                        or rec.context_length_required > pin.context_length
                    )
                    if mismatch and not self._consume_authorization(rec.session_id, rec.model_id):
                        decision = AdmissionDecision(
                            rec.request_id,
                            DecisionKind.DEFERRED_UNAUTHORIZED,
                            reason="background request differs from session pin without switch authorization",
                        )
                        status = "deferred"
                    else:
                        decision = AdmissionDecision(
                            rec.request_id, DecisionKind.ADMITTED
                        )
                        status = "pending"
            self._entries[rec.request_id] = _Entry(
                record=rec, status=status, decision=decision
            )
            self._order.append(rec.request_id)
            return decision

    def begin(self, request_id: str) -> None:
        """Mark a pending admitted request as in-flight (single-flight start)."""
        with self._lock:
            entry = self._entries.get(request_id)
            if entry is None or entry.status != "pending":
                raise ValueError(f"request {request_id} is not pending")
            entry.status = "in_flight"

    def run_admitted(self) -> int:
        """Execute every pending admitted request; return requests served.

        Served count includes in-flight requests (single-flight) because a
        coalesced duplicate is served by the in-flight execution.
        """
        with self._lock:
            executed = 0
            in_flight = 0
            for rid in self._order:
                entry = self._entries[rid]
                if entry.status == "pending":
                    entry.status = "executed"
                    executed += 1
                elif entry.status == "in_flight":
                    in_flight += 1
            return executed + in_flight

    def cancel(self, request_id: str) -> bool:
        with self._lock:
            entry = self._entries.get(request_id)
            if entry is None or entry.status != "pending":
                return False
            entry.status = "canceled"
            entry.decision = AdmissionDecision(
                request_id, DecisionKind.CANCELED, reason="canceled by client"
            )
            return True

    def wait_for(self, request_id: str, timeout: float = 0.0) -> str:
        """Deterministic status query (no real waiting on this CPU path)."""
        with self._lock:
            entry = self._entries.get(request_id)
            if entry is None:
                raise ValueError(f"unknown request {request_id}")
            return entry.status

    def authorize_switch(
        self,
        session_id: str,
        model_id: str,
        approved_by: str,
        reason: str,
        ttl_s: float | None = None,
    ) -> None:
        """Mint a one-time, expiring authorization through an authenticated boundary."""
        if not str(approved_by).strip() or not str(reason).strip():
            raise ValueError(
                "switch authorization requires non-empty approved_by and reason"
            )
        validator = self._authorization_validator
        if validator is None or not validator(session_id, model_id, approved_by, reason):
            raise PermissionError("switch authorization was not authenticated")
        lifetime = self._authorization_ttl_s if ttl_s is None else ttl_s
        if lifetime <= 0:
            raise ValueError("switch authorization ttl_s must be positive")
        with self._lock:
            self._authorizations[(session_id, model_id)] = self._clock() + lifetime

    def deferred_ids(self) -> list[str]:
        with self._lock:
            return [
                rid for rid in self._order if self._entries[rid].status == "deferred"
            ]

    def requeue_deferred(self, session_id: str) -> list[AdmissionDecision]:
        """Re-evaluate deferred requests after authorizations; admit authorized."""
        with self._lock:
            results: list[AdmissionDecision] = []
            for rid in list(self._order):
                entry = self._entries[rid]
                if entry.status != "deferred" or entry.record.session_id != session_id:
                    continue
                if self._consume_authorization(session_id, entry.record.model_id):
                    entry.status = "pending"
                    entry.decision = AdmissionDecision(
                        rid,
                        DecisionKind.ADMITTED,
                        reason="re-queued after authorization",
                    )
                    results.append(entry.decision)
            return results

    def submit_with_retry(
        self,
        rec: RequestRecord,
        max_attempts: int = 3,
        attempt_hook: Callable[[RequestRecord], bool] | None = None,
    ) -> tuple[int, AdmissionDecision]:
        """Bounded retry with identity stable across attempts (same record)."""
        decision = self.submit(rec)
        if decision.kind is not DecisionKind.ADMITTED or attempt_hook is None:
            return (0, decision)
        for attempt in range(1, max_attempts + 1):
            if attempt_hook(rec):
                return (attempt, decision)
        return (
            max_attempts,
            AdmissionDecision(rec.request_id, DecisionKind.RETRY_EXHAUSTED),
        )

    def records(self) -> list[RequestRecord]:
        with self._lock:
            return [self._entries[rid].record for rid in self._order]
