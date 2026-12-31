"""P0 model-residency controls for the local LLM control plane.

Implements the six controls required after the 2026-12-31 model-registration
incident (checkpoint hermes-p0-recovery/20261231-134545):

- ``ModelResidencyGuard``   unexpected model unload / replacement detection
- ``ModelAffinity``         workload -> designated model binding
- ``RequestAttribution``    per-request attribution audit trail
- ``BoundedModelQueue``     bounded pending-load queue (overflow rejected)
- ``GpuLease``              VRAM-budgeted leases with expiry and renewal
- ``TransitionController``  authorized model transitions only
- ``ResidencyController``   composition used by observers / operators

Pure-Python, CPU-only, no I/O beyond injected callables; safe for unit tests.
Nothing here remaps distinct LoRA configurations: aliases must be declared
explicitly via :meth:`ResidencyController.register_alias`.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Iterable, Optional


class Violation(str, Enum):
    UNEXPECTED_UNLOAD = "unexpected_unload"
    UNEXPECTED_LOAD = "unexpected_load"
    UNAUTHORIZED_SWITCH = "unauthorized_switch"
    BACKEND_PID_REPLACEMENT = "backend_pid_replacement"
    MISSING_MODEL_REFERENCE = "missing_model_reference"
    QUEUE_OVERFLOW = "queue_overflow"
    LEASE_DENIED = "lease_denied"
    LEASE_EXPIRED = "lease_expired"


@dataclass(frozen=True)
class ViolationEvent:
    kind: Violation
    detail: str
    ts: float = field(default_factory=time.time)


Clock = Callable[[], float]


def _monotonic() -> float:
    return time.monotonic()


class ModelResidencyGuard:
    """Tracks the expected resident model set and observed backend PIDs.

    ``observe(loaded_models, gpu_pids)`` returns violations for:
    - models that dropped out of the loaded set without an authorized unload
    - models that appeared without an authorized load
    - backend PID churn for a model that stayed loaded (PID replacement)
    """

    def __init__(self, clock: Clock = _monotonic) -> None:
        self._clock = clock
        self._expected: set[str] = set()
        self._loaded: dict[str, int] = {}  # model -> backend pid
        self.events: list[ViolationEvent] = []

    def set_expected(self, models: Iterable[str]) -> None:
        self._expected = set(models)

    def authorize_unload(self, model: str) -> None:
        self._expected.discard(model)

    def authorize_load(self, model: str) -> None:
        self._expected.add(model)

    def observe(self, loaded: dict[str, int]) -> list[ViolationEvent]:
        out: list[ViolationEvent] = []
        now_loaded = set(loaded)
        for gone in self._loaded.keys() - now_loaded:
            if gone in self._expected:
                ev = ViolationEvent(Violation.UNEXPECTED_UNLOAD, f"{gone} unloaded unexpectedly", self._clock())
                out.append(ev)
                self.events.append(ev)
        for new in now_loaded - self._loaded.keys():
            if new not in self._expected:
                ev = ViolationEvent(Violation.UNEXPECTED_LOAD, f"{new} loaded without authorization", self._clock())
                out.append(ev)
                self.events.append(ev)
        for model in now_loaded & self._loaded.keys():
            if loaded[model] != self._loaded[model]:
                ev = ViolationEvent(
                    Violation.BACKEND_PID_REPLACEMENT,
                    f"{model} pid {self._loaded[model]} -> {loaded[model]}",
                    self._clock(),
                )
                out.append(ev)
                self.events.append(ev)
        self._loaded = dict(loaded)
        return out


class ModelAffinity:
    """Binds workloads to designated models; flags requests for other models."""

    def __init__(self) -> None:
        self._bindings: dict[str, str] = {}
        self.events: list[ViolationEvent] = []

    def bind(self, workload: str, model: str) -> None:
        self._bindings[workload] = model

    def resolve(self, workload: str, requested_model: Optional[str]) -> tuple[Optional[str], Optional[ViolationEvent]]:
        designated = self._bindings.get(workload)
        if designated is None:
            return requested_model, None
        if requested_model is None:
            return designated, None
        if requested_model != designated:
            ev = ViolationEvent(
                Violation.UNAUTHORIZED_SWITCH,
                f"workload {workload} requested {requested_model}, designated {designated}",
            )
            self.events.append(ev)
            return designated, ev
        return requested_model, None


class RequestAttribution:
    """Append-only audit trail of (request -> session/workload -> model)."""

    def __init__(self, clock: Clock = _monotonic) -> None:
        self._clock = clock
        self.records: list[dict] = []

    def attribute(self, *, request_id: str, session_id: str, workload: str, model: str) -> dict:
        rec = {
            "request_id": request_id,
            "session_id": session_id,
            "workload": workload,
            "model": model,
            "ts": self._clock(),
        }
        self.records.append(rec)
        return rec

    def missing_reference(self, *, request_id: str, model: str) -> ViolationEvent:
        ev = ViolationEvent(Violation.MISSING_MODEL_REFERENCE, f"{request_id} -> {model}", self._clock())
        return ev


class QueueOverflow(Exception):
    pass


class BoundedModelQueue:
    """FIFO bounded queue of pending model-load requests."""

    def __init__(self, maxsize: int) -> None:
        if maxsize < 1:
            raise ValueError("maxsize must be >= 1")
        self._max = maxsize
        self._items: list[str] = []

    def __len__(self) -> int:
        return len(self._items)

    def enqueue(self, model: str) -> None:
        if len(self._items) >= self._max:
            raise QueueOverflow(f"queue full ({self._max}); refused {model}")
        self._items.append(model)

    def dequeue(self) -> Optional[str]:
        return self._items.pop(0) if self._items else None

    @property
    def items(self) -> list[str]:
        return list(self._items)


class LeaseDenied(Exception):
    pass


@dataclass
class Lease:
    model: str
    vram_mib: int
    expires_at: float
    token: int


class GpuLease:
    """VRAM-budgeted leases. acquire() fails when the budget is exhausted."""

    def __init__(self, budget_mib: int, ttl_seconds: float, clock: Clock = _monotonic) -> None:
        self._budget = budget_mib
        self._ttl = ttl_seconds
        self._clock = clock
        self._active: dict[int, Lease] = {}
        self._next_token = 1
        self.events: list[ViolationEvent] = []

    def acquire(self, model: str, vram_mib: int) -> Lease:
        now = self._clock()
        self._expire(now)
        used = sum(lease.vram_mib for lease in self._active.values())
        if used + vram_mib > self._budget:
            ev = ViolationEvent(Violation.LEASE_DENIED, f"{model} needs {vram_mib}, used {used}/{self._budget}", now)
            self.events.append(ev)
            raise LeaseDenied(str(ev))
        token = self._next_token
        self._next_token += 1
        lease = Lease(model=model, vram_mib=vram_mib, expires_at=now + self._ttl, token=token)
        self._active[token] = lease
        return lease

    def renew(self, token: int) -> Lease:
        now = self._clock()
        lease = self._active.get(token)
        if lease is None:
            ev = ViolationEvent(Violation.LEASE_EXPIRED, f"token {token} unknown/expired", now)
            self.events.append(ev)
            raise LeaseDenied(str(ev))
        if lease.expires_at <= now:
            self._active.pop(token, None)
            ev = ViolationEvent(Violation.LEASE_EXPIRED, f"{lease.model} token {token} expired", now)
            self.events.append(ev)
            raise LeaseDenied(str(ev))
        lease.expires_at = now + self._ttl
        return lease

    def release(self, token: int) -> None:
        self._active.pop(token, None)

    def _expire(self, now: float) -> None:
        for token in [t for t, lease in self._active.items() if lease.expires_at <= now]:
            lease = self._active.pop(token)
            self.events.append(ViolationEvent(Violation.LEASE_EXPIRED, f"{lease.model} token {token} expired", now))

    @property
    def active(self) -> dict[int, Lease]:
        return dict(self._active)


class TransitionDenied(Exception):
    pass


@dataclass(frozen=True)
class TransitionRecord:
    frm: Optional[str]
    to: str
    approver: str
    ts: float


class TransitionController:
    """Model transitions require an explicit approver and a recorded decision.

    ``allow_reason`` policies are injected; default policy requires a
    non-empty approver and an explicit reason. Distinct LoRA configurations
    are never treated as aliases unless registered via the controller.
    """

    def __init__(self, clock: Clock = _monotonic) -> None:
        self._clock = clock
        self.history: list[TransitionRecord] = []
        self.denials: list[dict] = []

    def authorize(
        self,
        *,
        frm: Optional[str],
        to: str,
        approver: str,
        reason: str,
    ) -> TransitionRecord:
        if not approver or not reason:
            rec = {"frm": frm, "to": to, "reason": "missing approver/reason", "ts": self._clock()}
            self.denials.append(rec)
            raise TransitionDenied("explicit approver and reason required")
        rec = TransitionRecord(frm=frm, to=to, approver=approver, ts=self._clock())
        self.history.append(rec)
        return rec

    def is_authorized(self, frm: Optional[str], to: str) -> bool:
        return any(r.frm == frm and r.to == to for r in self.history)


class ResidencyController:
    """Composition point: guard + affinity + attribution + queue + leases + transitions."""

    def __init__(
        self,
        *,
        budget_mib: int,
        ttl_seconds: float,
        queue_maxsize: int,
        clock: Clock = _monotonic,
    ) -> None:
        self.guard = ModelResidencyGuard(clock=clock)
        self.affinity = ModelAffinity()
        self.attribution = RequestAttribution(clock=clock)
        self.queue = BoundedModelQueue(queue_maxsize)
        self.leases = GpuLease(budget_mib, ttl_seconds, clock=clock)
        self.transitions = TransitionController(clock=clock)
        self._aliases: dict[str, str] = {}

    def register_alias(self, alias: str, canonical: str) -> None:
        """Declare that ``alias`` is served by ``canonical`` (explicit only)."""
        self._aliases[alias] = canonical

    def resolve_alias(self, model: str) -> str:
        return self._aliases.get(model, model)

    def violations(self) -> list[ViolationEvent]:
        out: list[ViolationEvent] = []
        out.extend(self.guard.events)
        out.extend(self.affinity.events)
        out.extend(self.leases.events)
        return out