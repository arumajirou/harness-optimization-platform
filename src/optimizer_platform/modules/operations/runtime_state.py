"""Runtime state machine, worker identity and domain events.

Implements Issue #60 spec v1.0 §2 (MDD): the model lifecycle machine
``STOPPED → LEASE_PENDING → STARTING → LOADING → WARMING → READY``,
``READY ↔ BUSY``, ``READY/BUSY → DRAINING → STOPPING → VERIFYING_RELEASE →
STOPPED``, abnormal paths through ``FAILED → QUARANTINED`` and recovery only
via ``RECOVERING``. Atomic tmp+``os.replace`` persistence follows the
checkpoint pattern of :mod:`supervisor`. Domain is stdlib-only.
"""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any


class LifecycleState(str, Enum):
    STOPPED = "stopped"
    LEASE_PENDING = "lease_pending"
    STARTING = "starting"
    LOADING = "loading"
    WARMING = "warming"
    READY = "ready"
    BUSY = "busy"
    DRAINING = "draining"
    STOPPING = "stopping"
    VERIFYING_RELEASE = "verifying_release"
    FAILED = "failed"
    QUARANTINED = "quarantined"
    RECOVERING = "recovering"


#: States in which a start sequence is in progress (idempotent ensure target).
IN_PROGRESS_STATES = frozenset(
    {
        LifecycleState.LEASE_PENDING,
        LifecycleState.STARTING,
        LifecycleState.LOADING,
        LifecycleState.WARMING,
    }
)

VALID_TRANSITIONS: dict[LifecycleState, frozenset[LifecycleState]] = {
    LifecycleState.STOPPED: frozenset({LifecycleState.LEASE_PENDING}),
    LifecycleState.LEASE_PENDING: frozenset({LifecycleState.STARTING, LifecycleState.FAILED}),
    LifecycleState.STARTING: frozenset({LifecycleState.LOADING, LifecycleState.FAILED}),
    LifecycleState.LOADING: frozenset({LifecycleState.WARMING, LifecycleState.FAILED}),
    LifecycleState.WARMING: frozenset({LifecycleState.READY, LifecycleState.FAILED}),
    LifecycleState.READY: frozenset({LifecycleState.BUSY, LifecycleState.DRAINING, LifecycleState.FAILED}),
    LifecycleState.BUSY: frozenset({LifecycleState.READY, LifecycleState.DRAINING, LifecycleState.FAILED}),
    LifecycleState.DRAINING: frozenset({LifecycleState.STOPPING, LifecycleState.FAILED}),
    LifecycleState.STOPPING: frozenset({LifecycleState.VERIFYING_RELEASE, LifecycleState.FAILED}),
    LifecycleState.VERIFYING_RELEASE: frozenset({LifecycleState.STOPPED, LifecycleState.FAILED}),
    LifecycleState.FAILED: frozenset({LifecycleState.QUARANTINED, LifecycleState.RECOVERING}),
    LifecycleState.QUARANTINED: frozenset({LifecycleState.RECOVERING}),
    LifecycleState.RECOVERING: frozenset({LifecycleState.STOPPED, LifecycleState.QUARANTINED}),
}


class InvalidTransition(Exception):
    pass


@dataclass
class RuntimeState:
    resident_model: str | None = None
    phase: LifecycleState = LifecycleState.STOPPED
    lease_token: int | None = None
    lease_epoch: int = 0
    restart_counts: dict[str, int] = field(default_factory=dict)
    last_error: str | None = None
    command_ledger: dict[str, dict] = field(default_factory=dict)
    #: J-02: recorded desired WorkerIdentity (dataclasses.asdict shape).
    #: Recovery only adopts an observed worker when its identity verifies
    #: against this record; legacy state files without the key load as None.
    worker_identity: dict | None = None


class RuntimeStateStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def load(self) -> RuntimeState:
        if not self.path.exists():
            return RuntimeState()
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        return RuntimeState(
            resident_model=raw.get("resident_model"),
            phase=LifecycleState(raw.get("phase", LifecycleState.STOPPED.value)),
            lease_token=raw.get("lease_token"),
            lease_epoch=int(raw.get("lease_epoch") or 0),
            restart_counts=dict(raw.get("restart_counts", {})),
            last_error=raw.get("last_error"),
            command_ledger=dict(raw.get("command_ledger", {})),
            worker_identity=raw.get("worker_identity"),
        )

    def save(self, state: RuntimeState) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {
                "resident_model": state.resident_model,
                "phase": state.phase.value,
                "lease_token": state.lease_token,
                "lease_epoch": state.lease_epoch,
                "restart_counts": state.restart_counts,
                "last_error": state.last_error,
                "command_ledger": state.command_ledger,
                "worker_identity": state.worker_identity,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp, self.path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

    def transition(self, state: RuntimeState, to: LifecycleState) -> RuntimeState:
        if to not in VALID_TRANSITIONS[state.phase]:
            raise InvalidTransition(f"{state.phase.value} -> {to.value} is not an allowed transition")
        state.phase = to
        self.save(state)
        return state


# -- Worker identity: PID reuse safety (spec test 11) --


@dataclass(frozen=True)
class WorkerIdentity:
    """Unit/pid/boot-id/cgroup/endpoint/config-hash bound worker identity.

    Identity is never PID alone: a reused PID with different start ticks or
    boot-id is a *different* worker (fail-closed).
    """

    unit_name: str
    pid: int
    process_start_ticks: int
    boot_id: str
    cgroup: str
    endpoint: str
    config_hash: str

    def __post_init__(self) -> None:
        if not self.unit_name or not self.boot_id or not self.cgroup or not self.config_hash:
            raise ValueError("WorkerIdentity requires unit_name, boot_id, cgroup, config_hash")
        if self.pid <= 0 or self.process_start_ticks < 0:
            raise ValueError("WorkerIdentity requires positive pid and non-negative start ticks")

    def matches(self, other: "WorkerIdentity") -> bool:
        return (
            self.unit_name == other.unit_name
            and self.pid == other.pid
            and self.process_start_ticks == other.process_start_ticks
            and self.boot_id == other.boot_id
            and self.cgroup == other.cgroup
            and self.config_hash == other.config_hash
        )


# -- Domain events with correlation/causation ids (spec §1) --


@dataclass(frozen=True)
class DomainEvent:
    kind: str
    event_id: str
    correlation_id: str
    causation_id: str | None
    model_id: str | None
    timestamp: float
    fields: dict[str, Any] = field(default_factory=dict)


class EventJournal:
    """In-memory append-only journal; persistence/redaction land in RT08."""

    def __init__(self, clock=None) -> None:
        import time as _time

        self._clock = clock or _time.time
        self._events: list[DomainEvent] = []

    def append(
        self,
        kind: str,
        *,
        model_id: str | None = None,
        correlation_id: str | None = None,
        causation_id: str | None = None,
        **fields: Any,
    ) -> DomainEvent:
        event = DomainEvent(
            kind=kind,
            event_id=uuid.uuid4().hex,
            correlation_id=correlation_id or uuid.uuid4().hex,
            causation_id=causation_id,
            model_id=model_id,
            timestamp=self._clock(),
            fields=fields,
        )
        self._events.append(event)
        return event

    def events(self) -> list[DomainEvent]:
        return list(self._events)
