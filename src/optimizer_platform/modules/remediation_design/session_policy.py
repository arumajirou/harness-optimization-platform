"""Session model policy: SESSION_MODEL_POLICY.md P1-P8 (pinning, adoption, drift).

A session pins its model on admission. Later requests that do not match the pin
are implicit switches and are rejected; only an explicit escalation changes the
pin. Resident adoption (P4) requires ctx sufficiency AND adapter equality.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .canonical import normalize_adapters


class ImplicitSwitchRejected(Exception):
    """P2: a request for a model other than the session pin."""


class MissingSessionRecord(Exception):
    """Restoration without a persisted record: admission must be re-run."""


@dataclass(frozen=True)
class DriftFinding:
    session_id: str
    session_value: str
    agent_value: str


@dataclass(frozen=True)
class RequiredContext:
    ctx: int
    adapters: tuple = ()


@dataclass(frozen=True)
class ResidentTuple:
    ctx: int
    adapters: tuple = ()


def adopt_or_escalate(required: RequiredContext, resident: ResidentTuple) -> str:
    """P4: adopt the resident only when ctx suffices and adapters match exactly."""
    if resident.ctx < required.ctx:
        return "escalate"
    if normalize_adapters(required.adapters) != normalize_adapters(resident.adapters):
        return "escalate"
    return "adopt"


class SessionPolicy:
    def __init__(self) -> None:
        self._pins: dict[str, str] = {}

    def pin(self, session_id: str, canonical_id: str) -> None:
        """P1: admission pins the session to a canonical id."""
        self._pins[session_id] = canonical_id

    def request(self, session_id: str, canonical_id: str) -> str:
        """Steady-state check: match the pin, or reject (P2). Unpinned sessions adopt."""
        pinned = self._pins.get(session_id)
        if pinned is None:
            self._pins[session_id] = canonical_id
            return canonical_id
        if pinned != canonical_id:
            raise ImplicitSwitchRejected(
                f"session {session_id!r} pinned to {pinned!r}, requested {canonical_id!r}"
            )
        return canonical_id

    def escalate(self, session_id: str, canonical_id: str) -> None:
        """P3: explicit escalation is the only path that changes a pin."""
        self._pins[session_id] = canonical_id

    def to_record(self, session_id: str) -> dict[str, Any]:
        if session_id not in self._pins:
            raise MissingSessionRecord(f"session {session_id!r} has no pin to record")
        return {"session_id": session_id, "canonical_id": self._pins[session_id]}

    def restore(self, session_id: str, record: dict[str, Any] | None) -> None:
        """Restoration: replay the persisted pin; never guess a missing record."""
        if record is None:
            raise MissingSessionRecord(f"no persisted record for session {session_id!r}")
        self._pins[session_id] = record["canonical_id"]

    def check_agent_conflict(self, session_id: str, agent_model: str) -> DriftFinding | None:
        """P8: the pin wins; a conflicting agent config is recorded as drift."""
        pinned = self._pins.get(session_id)
        if pinned is None or pinned == agent_model:
            return None
        return DriftFinding(
            session_id=session_id, session_value=pinned, agent_value=agent_model
        )