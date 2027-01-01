"""Session Stale Guard core logic (Phase 11).

Structural prevention of implicit model switches within and across sessions:
a session pins its full model identity (provider, model ref, tier-1 weight
key, tier-2 adapter set, context cap, tier-3 runtime key) at admission.
Only an explicit, approved escalation may change the pin (advancing the
session generation); stale generations are rejected; fallback never switches
the model implicitly. The audit log is append-only with a verifiable hash
chain.

Pure domain logic: no SDK, DB, GPU or network dependencies. Design sources:
audit-load-unload-20270101/phase11/SESSION_MODEL_PIN_DESIGN.md and
phase11/SESSION_STALE_GUARD_DESIGN.md; phase7/SESSION_POLICY_V2.md (P2/P6/P8).
"""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from optimizer_platform.modules.client_config_drift.drift import ModelRef

__all__ = [
    "GENESIS_HASH",
    "AuditRecord",
    "EscalationTicket",
    "ModelIdentity",
    "ModelRef",
    "RetryControl",
    "SessionGuard",
    "StaleGenerationError",
    "StaleGuardViolation",
]

#: Fixed prefix hash so the first audit record carries a non-empty prev_hash.
GENESIS_HASH = hashlib.sha256(b"session-stale-guard:genesis").hexdigest()


class StaleGuardViolation(RuntimeError):
    """An implicit model switch (or other guard invariant breach) was refused."""


class StaleGenerationError(StaleGuardViolation):
    """A request or restore carried a generation inconsistent with the pin."""


@dataclass(frozen=True)
class ModelIdentity:
    """Full identity pinned per session (design §2).

    tier1 = weight_key, tier2 = weight_key + adapter_set,
    tier3 = runtime_key; ctx_cap is the admission-time context ceiling.
    """

    provider: str
    model_ref: ModelRef
    weight_key: str
    adapter_set: tuple[str, ...]
    ctx_cap: int
    runtime_key: str


@dataclass(frozen=True)
class EscalationTicket:
    """Explicit management operation — the only path that mutates a pin."""

    session_id: str
    to_identity: ModelIdentity
    reason: str
    approved_by: str


@dataclass(frozen=True)
class AuditRecord:
    """One append-only audit entry; hash covers every field but itself."""

    seq: int
    ts: str
    event: str
    session: str
    generation: int
    decision: str
    detail: str
    prev_hash: str
    hash: str


@dataclass(frozen=True)
class RetryControl:
    """Bounded retry policy: identity is stable across all attempts."""

    api_max_retries: int
    identity: ModelIdentity

    @property
    def max_attempts(self) -> int:
        return 1 + max(0, self.api_max_retries)

    def identity_for_attempt(self, attempt: int) -> ModelIdentity:
        if not 0 <= attempt < self.max_attempts:
            raise IndexError(f"attempt {attempt} outside 0..{self.max_attempts - 1}")
        return self.identity


def _record_hash(
    seq: int,
    ts: str,
    event: str,
    session: str,
    generation: int,
    decision: str,
    detail: str,
    prev_hash: str,
) -> str:
    payload = (
        f"{seq}|{ts}|{event}|{session}|{generation}|{decision}|{detail}|{prev_hash}"
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class SessionGuard:
    """Pin-on-admission guard with generation, escalation, restore and audit."""

    def __init__(self, clock: Callable[[], str] | None = None) -> None:
        self._clock: Callable[[], str] = clock or (
            lambda: datetime.now(UTC).isoformat()
        )
        self._lock = threading.RLock()
        self._pins: dict[str, tuple[ModelIdentity, int]] = {}
        self._audit: list[AuditRecord] = []

    # -- admission / restore ------------------------------------------------

    def admit(
        self,
        session_id: str,
        identity: ModelIdentity,
        parent_session: str | None = None,
    ) -> None:
        """Fix the session model identity; re-admission is not allowed."""
        with self._lock:
            if session_id in self._pins:
                raise ValueError(
                    f"session {session_id} already admitted; use escalate to change identity"
                )
            detail = "gen=1"
            if parent_session is not None and parent_session in self._pins:
                parent_identity = self._pins[parent_session][0]
                if identity != parent_identity:
                    raise StaleGuardViolation(
                        f"child identity differs from parent pin of {parent_session}"
                    )
                detail += f" parent={parent_session}"
            self._pins[session_id] = (identity, 1)
            self._record("ADMIT", session_id, 1, "ADMIT", detail)

    def restore(
        self, session_id: str, identity: ModelIdentity, saved_generation: int
    ) -> None:
        """Adopt stored identity/generation; stale or forward generations refused."""
        with self._lock:
            if saved_generation < 1:
                raise ValueError("saved generation must be >= 1")
            if session_id in self._pins:
                current = self._pins[session_id][1]
                if saved_generation != current:
                    raise StaleGenerationError(
                        f"stored generation {saved_generation} != current {current}"
                    )
                generation = current
            else:
                generation = saved_generation
            self._pins[session_id] = (identity, generation)
            self._record(
                "RESTORE",
                session_id,
                generation,
                "RESTORE",
                f"saved_gen={saved_generation}",
            )

    # -- steady-state validation ---------------------------------------------

    def validate_request(
        self,
        session_id: str,
        identity: ModelIdentity,
        generation: int | None = None,
    ) -> tuple[str, str | None]:
        """Return (ADMIT|REJECT, reason). Never mutates the pin."""
        with self._lock:
            if session_id not in self._pins:
                raise StaleGuardViolation(f"session {session_id} not admitted")
            pinned, current = self._pins[session_id]
            if generation is not None:
                if generation < current:
                    raise StaleGenerationError(
                        f"stale generation {generation} < current {current}"
                    )
                if generation > current:
                    raise StaleGuardViolation(
                        f"generation {generation} ahead of current {current}"
                    )
            reason = self._mismatch(pinned, identity)
            if reason is None:
                self._record("ADMIT", session_id, current, "ADMIT", "validated")
                return "ADMIT", None
            self._record("REJECT", session_id, current, "REJECT", reason)
            return "REJECT", reason

    def enforce(
        self,
        session_id: str,
        identity: ModelIdentity,
        generation: int | None = None,
    ) -> None:
        """validate_request with fail-fast exception on REJECT."""
        decision, reason = self.validate_request(session_id, identity, generation)
        if decision == "REJECT":
            raise StaleGuardViolation(f"stale guard violation: {reason}")

    @staticmethod
    def _mismatch(pinned: ModelIdentity, requested: ModelIdentity) -> str | None:
        """First failing check in design §4 order; None means compatible."""
        if requested.provider != pinned.provider:
            return "provider_mismatch"
        if requested.model_ref != pinned.model_ref:
            return "model_ref_mismatch"
        if requested.weight_key != pinned.weight_key:
            return "weight_mismatch"
        if set(requested.adapter_set) != set(pinned.adapter_set):
            return "adapter_mismatch"
        if requested.ctx_cap > pinned.ctx_cap:
            return "ctx_mismatch"
        if requested.runtime_key != pinned.runtime_key:
            return "runtime_mismatch"
        return None

    # -- explicit management operations ---------------------------------------

    def escalate(self, session_id: str, ticket: EscalationTicket) -> None:
        """The only pin-mutating path; advances the generation by one."""
        with self._lock:
            if ticket.session_id != session_id:
                raise ValueError("ticket session_id does not match target session")
            if not ticket.reason.strip() or not ticket.approved_by.strip():
                raise ValueError("escalation requires non-empty reason and approved_by")
            if session_id not in self._pins:
                raise StaleGuardViolation(f"session {session_id} not admitted")
            new_generation = self._pins[session_id][1] + 1
            self._pins[session_id] = (ticket.to_identity, new_generation)
            self._record(
                "ESCALATE",
                session_id,
                new_generation,
                "ESCALATE",
                f"reason={ticket.reason} approved_by={ticket.approved_by}",
            )

    def fallback_event(
        self, session_id: str, explicit_event: bool, detail: str
    ) -> bool:
        """Record an explicit fallback event; never switches the model."""
        with self._lock:
            if session_id not in self._pins:
                raise StaleGuardViolation(f"session {session_id} not admitted")
            if not explicit_event:
                return False
            self._record(
                "FALLBACK_EVENT",
                session_id,
                self._pins[session_id][1],
                "RECORDED",
                detail,
            )
            return True

    def retry_control(
        self, api_max_retries: int, identity: ModelIdentity
    ) -> RetryControl:
        return RetryControl(api_max_retries=api_max_retries, identity=identity)

    # -- introspection / audit -------------------------------------------------

    def resolve(self, session_id: str) -> ModelIdentity:
        with self._lock:
            if session_id not in self._pins:
                raise StaleGuardViolation(f"session {session_id} not admitted")
            return self._pins[session_id][0]

    def generation(self, session_id: str) -> int:
        with self._lock:
            if session_id not in self._pins:
                raise StaleGuardViolation(f"session {session_id} not admitted")
            return self._pins[session_id][1]

    def audit_records(self) -> list[AuditRecord]:
        with self._lock:
            return self._audit

    def verify_chain(self) -> bool:
        """Recompute the hash chain; False on any tampering or gap."""
        with self._lock:
            previous = GENESIS_HASH
            for record in self._audit:
                if record.prev_hash != previous:
                    return False
                recomputed = _record_hash(
                    record.seq,
                    record.ts,
                    record.event,
                    record.session,
                    record.generation,
                    record.decision,
                    record.detail,
                    record.prev_hash,
                )
                if record.hash != recomputed:
                    return False
                previous = record.hash
            return True

    def _record(
        self,
        event: str,
        session_id: str,
        generation: int,
        decision: str,
        detail: str,
    ) -> None:
        previous = self._audit[-1].hash if self._audit else GENESIS_HASH
        seq = len(self._audit) + 1
        ts = self._clock()
        self._audit.append(
            AuditRecord(
                seq=seq,
                ts=ts,
                event=event,
                session=session_id,
                generation=generation,
                decision=decision,
                detail=detail,
                prev_hash=previous,
                hash=_record_hash(
                    seq, ts, event, session_id, generation, decision, detail, previous
                ),
            )
        )
