"""P0 model-residency controls for the local LLM control plane.

Implements the controls required after the 2026-12-31 model-registration
incident (checkpoint hermes-p0-recovery/20261231-134545) and the fail-closed
hardening requested in Issue #60:

- ``ModelResidencyGuard``   unexpected model unload / replacement detection
- ``ModelAffinity``         workload -> designated model binding (fail-closed)
- ``RequestAttribution``    per-request attribution audit trail
- ``BoundedModelQueue``     bounded, fair, deadline-aware pending-load queue
- ``GpuLease``              concurrency-safe exclusive GPU lease with owner,
                            expiry, renewal and bounded waiting
- ``TransitionController``  one-time, request-bound, expiring approvals
- ``CircuitBreaker``        bounded failure isolation with cooldown
- ``CancellationToken``     cooperative cancellation propagation
- ``ResidencyController``   composition + guarded request dispatch

Pure-Python, CPU-only, no I/O beyond injected callables; safe for unit tests.
Nothing here remaps distinct model configurations: aliases must be declared
explicitly via :meth:`ResidencyController.register_alias` and are rejected on
effective-configuration fingerprint mismatch (fail-closed).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from enum import Enum
from typing import TypeVar

T = TypeVar("T")


class Violation(str, Enum):
    UNEXPECTED_UNLOAD = "unexpected_unload"
    UNEXPECTED_LOAD = "unexpected_load"
    UNAUTHORIZED_SWITCH = "unauthorized_switch"
    BACKEND_PID_REPLACEMENT = "backend_pid_replacement"
    MISSING_MODEL_REFERENCE = "missing_model_reference"
    QUEUE_OVERFLOW = "queue_overflow"
    QUEUE_TIMEOUT = "queue_timeout"
    LEASE_DENIED = "lease_denied"
    LEASE_EXPIRED = "lease_expired"
    LEASE_WAIT_TIMEOUT = "lease_wait_timeout"
    ALIAS_FINGERPRINT_MISMATCH = "alias_fingerprint_mismatch"
    TRANSITION_REPLAY = "transition_replay"
    TRANSITION_EXPIRED = "transition_expired"
    CIRCUIT_OPEN = "circuit_open"
    REQUEST_CANCELLED = "request_cancelled"
    DRAIN_TIMEOUT = "drain_timeout"


@dataclass(frozen=True)
class ViolationEvent:
    kind: Violation
    detail: str
    ts: float = field(default_factory=time.time)


Clock = Callable[[], float]


def _monotonic() -> float:
    return time.monotonic()


class UnauthorizedTransition(Exception):
    """Fail-closed: a request for a non-designated model is rejected, never remapped."""


class AliasMismatch(Exception):
    """An alias whose effective-configuration fingerprint does not match."""


class QueueTimeout(Exception):
    """A queued load request exceeded its deadline."""


class LeaseWaitTimeout(Exception):
    """Bounded wait for an exclusive GPU lease expired."""


class CircuitOpen(Exception):
    """The circuit breaker is open; requests are rejected, not retried blindly."""


class RequestCancelled(Exception):
    """Cooperative cancellation was observed before or during dispatch."""


class DrainTimeout(Exception):
    """Graceful drain did not finish within its bounded timeout."""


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
    """Binds workloads to designated models; rejects (never substitutes) others.

    Fail-closed (Issue #60 item 1): a request whose ``requested_model`` differs
    from the workload's designated model raises :class:`UnauthorizedTransition`
    and records a violation. The designated model is never returned in place of
    the requested one.
    """

    def __init__(self) -> None:
        self._bindings: dict[str, str] = {}
        self.events: list[ViolationEvent] = []

    def bind(self, workload: str, model: str) -> None:
        self._bindings[workload] = model

    def resolve(self, workload: str, requested_model: str | None) -> str | None:
        designated = self._bindings.get(workload)
        if designated is None:
            return requested_model
        if requested_model is None:
            return designated
        if requested_model != designated:
            ev = ViolationEvent(
                Violation.UNAUTHORIZED_SWITCH,
                f"workload {workload} requested {requested_model}, designated {designated}",
            )
            self.events.append(ev)
            raise UnauthorizedTransition(str(ev))
        return requested_model


class RequestAttribution:
    """Append-only audit trail of (request -> session/workload -> model)."""

    def __init__(self, clock: Clock = _monotonic) -> None:
        self._clock = clock
        self.records: list[dict] = []

    def attribute(self, *, request_id: str, session_id: str, workload: str, model: str) -> dict:
        # Issue #60 item E: the unattributed sentinel is never a verified
        # production identity; genuine ids must be injected by the caller.
        rec = {
            "request_id": request_id,
            "session_id": session_id,
            "workload": workload,
            "model": model,
            "verified": session_id != "unattributed" and workload != "unattributed",
            "ts": self._clock(),
        }
        self.records.append(rec)
        return rec

    def missing_reference(self, *, request_id: str, model: str) -> ViolationEvent:
        ev = ViolationEvent(Violation.MISSING_MODEL_REFERENCE, f"{request_id} -> {model}", self._clock())
        return ev


class QueueOverflow(Exception):
    pass


@dataclass
class _QueueItem:
    model: str
    enqueued_at: float
    deadline: float | None
    served: int = 0
    request_id: str | None = None


class BoundedModelQueue:
    """Bounded, fairness-aware pending-load queue with per-item deadlines.

    Fairness / starvation prevention (Issue #60): dequeue returns the item of
    the model that has been served least, breaking ties by earliest enqueue.
    Items past their deadline are dropped with a ``QUEUE_TIMEOUT`` event
    instead of being served late.

    Request-bound admission (Issue #60 P1-02): items may carry a
    ``request_id``; :meth:`admit` blocks (bounded by the item deadline or
    token cancellation) until the item is the fair-choice one, and
    :meth:`cancel` removes a request's item for cleanup.
    """

    def __init__(self, maxsize: int, clock: Clock = _monotonic) -> None:
        if maxsize < 1:
            raise ValueError("maxsize must be >= 1")
        self._max = maxsize
        self._clock = clock
        self._items: list[_QueueItem] = []
        self._served_per_model: dict[str, int] = {}
        self.events: list[ViolationEvent] = []

    def __len__(self) -> int:
        return len(self._items)

    def enqueue(self, model: str, deadline: float | None = None, request_id: str | None = None) -> None:
        if len(self._items) >= self._max:
            ev = ViolationEvent(Violation.QUEUE_OVERFLOW, f"queue full ({self._max}); refused {model}", self._clock())
            self.events.append(ev)
            raise QueueOverflow(str(ev))
        self._items.append(
            _QueueItem(model=model, enqueued_at=self._clock(), deadline=deadline, request_id=request_id)
        )

    def _find(self, request_id: str) -> _QueueItem | None:
        for item in self._items:
            if item.request_id == request_id:
                return item
        return None

    def cancel(self, request_id: str) -> bool:
        """Remove a request's queued item (cancellation / failure cleanup)."""
        item = self._find(request_id)
        if item is None:
            return False
        self._items.remove(item)
        return True

    def admit(self, request_id: str, *, token: CancellationToken | None = None, poll_seconds: float = 0.01) -> str:
        """Wait until ``request_id``'s item is the fair choice, then serve it.

        Raises :class:`QueueTimeout` when the item expires or leaves the
        queue, and :class:`RequestCancelled` (removing the item) when the
        token is cancelled while waiting.
        """
        while True:
            self._drop_expired()
            if token is not None and token.cancelled:
                self.cancel(request_id)
                raise RequestCancelled(f"{request_id} cancelled while queued")
            if self._find(request_id) is None:
                raise QueueTimeout(f"{request_id} left the queue without being served")
            best = min(
                self._items,
                key=lambda it: (self._served_per_model.get(it.model, 0), it.enqueued_at),
            )
            if best.request_id == request_id:
                self._items.remove(best)
                self._served_per_model[best.model] = self._served_per_model.get(best.model, 0) + 1
                return best.model
            time.sleep(poll_seconds)

    def _drop_expired(self) -> None:
        now = self._clock()
        keep: list[_QueueItem] = []
        for item in self._items:
            if item.deadline is not None and item.deadline <= now:
                ev = ViolationEvent(Violation.QUEUE_TIMEOUT, f"{item.model} exceeded queue deadline", now)
                self.events.append(ev)
            else:
                keep.append(item)
        self._items = keep

    def dequeue(self) -> str | None:
        self._drop_expired()
        if not self._items:
            return None
        best = min(
            self._items,
            key=lambda it: (self._served_per_model.get(it.model, 0), it.enqueued_at),
        )
        self._items.remove(best)
        self._served_per_model[best.model] = self._served_per_model.get(best.model, 0) + 1
        return best.model

    @property
    def items(self) -> list[str]:
        return [item.model for item in self._items]


class LeaseDenied(Exception):
    pass


@dataclass
class Lease:
    model: str
    vram_mib: int
    expires_at: float
    token: int
    owner: str | None = None
    in_use: bool = False


class GpuLease:
    """Concurrency-safe exclusive GPU lease with VRAM budget and bounded wait.

    Issue #60 item 2: all state transitions hold an internal lock, so
    concurrent acquire/release/renew/expiry cannot interleave. With
    ``exclusive=True`` (default) at most one lease is active at a time;
    ``acquire(..., wait_seconds=...)`` bounds how long a caller waits for the
    lease to free instead of blocking forever.
    """

    def __init__(
        self,
        budget_mib: int,
        ttl_seconds: float,
        clock: Clock = _monotonic,
        *,
        exclusive: bool = True,
        poll_seconds: float = 0.01,
    ) -> None:
        self._budget = budget_mib
        self._ttl = ttl_seconds
        self._clock = clock
        self._exclusive = exclusive
        self._poll = poll_seconds
        self._lock = threading.RLock()
        self._active: dict[int, Lease] = {}
        self._next_token = 1
        self.events: list[ViolationEvent] = []

    def acquire(self, model: str, vram_mib: int, *, owner: str | None = None, wait_seconds: float | None = None) -> Lease:
        if wait_seconds is not None and wait_seconds <= 0:
            wait_seconds = None  # "do not wait" semantics: immediate denial when blocked
        deadline = None if wait_seconds is None else self._clock() + wait_seconds
        with self._lock:
            while True:
                now = self._clock()
                self._expire(now)
                used = sum(lease.vram_mib for lease in self._active.values())
                blocked_by_exclusivity = self._exclusive and self._active
                if blocked_by_exclusivity or used + vram_mib > self._budget:
                    if deadline is None:
                        reason = "exclusive lease held" if blocked_by_exclusivity else f"budget {used}/{self._budget}"
                        ev = ViolationEvent(Violation.LEASE_DENIED, f"{model} denied: {reason}", now)
                        self.events.append(ev)
                        raise LeaseDenied(str(ev))
                    if self._clock() >= deadline:
                        ev = ViolationEvent(
                            Violation.LEASE_WAIT_TIMEOUT, f"{model} waited past bounded lease wait", self._clock()
                        )
                        self.events.append(ev)
                        raise LeaseWaitTimeout(str(ev))
                else:
                    break
                # bounded sleep outside lock-free path: release lock while polling
                self._lock.release()
                try:
                    time.sleep(min(self._poll, max(0.0, deadline - self._clock())))
                finally:
                    self._lock.acquire()
        with self._lock:
            now = self._clock()
            token = self._next_token
            self._next_token += 1
            lease = Lease(model=model, vram_mib=vram_mib, expires_at=now + self._ttl, token=token, owner=owner)
            self._active[token] = lease
            return lease

    def renew(self, token: int) -> Lease:
        with self._lock:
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

    def release(self, token: int, *, owner: str | None = None) -> None:
        with self._lock:
            lease = self._active.get(token)
            if lease is None:
                return
            if owner is not None and lease.owner is not None and lease.owner != owner:
                ev = ViolationEvent(
                    Violation.LEASE_DENIED, f"release by wrong owner {owner} for {lease.model}", self._clock()
                )
                self.events.append(ev)
                raise LeaseDenied(str(ev))
            self._active.pop(token, None)

    def set_in_use(self, token: int, in_use: bool, *, owner: str | None = None) -> None:
        """Mark a lease as backing a live backend call (Issue #60 item C).

        In-use leases are never expired by the sweep: a running backend
        request must not lose exclusive GPU protection because its TTL ran
        out mid-call. Callers renew or finish the call explicitly.
        """
        with self._lock:
            lease = self._active.get(token)
            if lease is None:
                return
            if owner is not None and lease.owner is not None and lease.owner != owner:
                ev = ViolationEvent(
                    Violation.LEASE_DENIED, f"in_use change by wrong owner {owner}", self._clock()
                )
                self.events.append(ev)
                raise LeaseDenied(str(ev))
            lease.in_use = in_use
            if in_use:
                lease.expires_at = self._clock() + self._ttl

    def _expire(self, now: float) -> None:
        for token in [
            t for t, lease in self._active.items() if lease.expires_at <= now and not lease.in_use
        ]:
            lease = self._active.pop(token)
            self.events.append(ViolationEvent(Violation.LEASE_EXPIRED, f"{lease.model} token {token} expired", now))

    @property
    def active(self) -> dict[int, Lease]:
        with self._lock:
            return dict(self._active)


class TransitionDenied(Exception):
    pass


@dataclass(frozen=True)
class TransitionRecord:
    frm: str | None
    to: str
    approver: str
    ts: float
    token: int = 0
    request_id: str | None = None
    expires_at: float | None = None
    reason: str = ""


class TransitionController:
    """One-time, request-bound, expiring transition approvals (Issue #60 item 3).

    ``authorize`` records an approval bound to a request id with an expiry.
    ``consume`` accepts it exactly once for the bound (frm, to) pair; replays
    and expired approvals raise :class:`TransitionDenied`. Historical approvals
    never authorize a later, different transition.
    """

    def __init__(self, clock: Clock = _monotonic, *, default_ttl_seconds: float = 300.0) -> None:
        self._clock = clock
        self._default_ttl = default_ttl_seconds
        self._lock = threading.RLock()
        self.history: list[TransitionRecord] = []
        self.denials: list[dict] = []
        self._pending: dict[int, TransitionRecord] = {}
        self._next_token = 1

    def authorize(
        self,
        *,
        frm: str | None,
        to: str,
        approver: str,
        reason: str,
        request_id: str | None = None,
        ttl_seconds: float | None = None,
    ) -> TransitionRecord:
        if not approver or not reason:
            rec = {"frm": frm, "to": to, "reason": "missing approver/reason", "ts": self._clock()}
            self.denials.append(rec)
            raise TransitionDenied("explicit approver and reason required")
        ttl = self._default_ttl if ttl_seconds is None else ttl_seconds
        now = self._clock()
        with self._lock:
            token = self._next_token
            self._next_token += 1
            record = TransitionRecord(
                frm=frm,
                to=to,
                approver=approver,
                ts=now,
                token=token,
                request_id=request_id,
                expires_at=now + ttl,
                reason=reason,
            )
            self.history.append(record)
            self._pending[token] = record
            return record

    def consume(self, request_id: str | None, frm: str | None, to: str) -> TransitionRecord:
        now = self._clock()
        with self._lock:
            for token, record in list(self._pending.items()):
                if record.to != to or record.frm != frm:
                    continue
                if record.request_id is not None and record.request_id != request_id:
                    continue
                self._pending.pop(token, None)
                if record.expires_at is not None and record.expires_at <= now:
                    self.denials.append({"frm": frm, "to": to, "reason": "expired", "ts": now})
                    raise TransitionDenied(f"approval for {frm} -> {to} expired")
                return record
            self.denials.append({"frm": frm, "to": to, "reason": "no matching approval", "ts": now})
            raise TransitionDenied(f"no active approval for {frm} -> {to}")

    def is_authorized(self, frm: str | None, to: str) -> bool:
        """True only for a pending, unexpired approval (never a historical one)."""
        now = self._clock()
        with self._lock:
            return any(
                r.frm == frm
                and r.to == to
                and (r.expires_at is None or r.expires_at > now)
                for r in self._pending.values()
            )


class CircuitBreaker:
    """Bounded failure isolation: opens after ``threshold`` consecutive failures."""

    def __init__(self, threshold: int, cooldown_seconds: float, clock: Clock = _monotonic) -> None:
        if threshold < 1:
            raise ValueError("threshold must be >= 1")
        self._threshold = threshold
        self._cooldown = cooldown_seconds
        self._clock = clock
        self._failures = 0
        self._opened_at: float | None = None
        self.events: list[ViolationEvent] = []

    @property
    def state(self) -> str:
        if self._opened_at is None:
            return "closed"
        if self._clock() - self._opened_at >= self._cooldown:
            return "half-open"
        return "open"

    def record_success(self) -> None:
        self._failures = 0
        self._opened_at = None

    def record_failure(self) -> None:
        self._failures += 1
        if self._failures >= self._threshold and self._opened_at is None:
            self._opened_at = self._clock()
            self.events.append(
                ViolationEvent(Violation.CIRCUIT_OPEN, f"opened after {self._failures} failures", self._clock())
            )

    def guard(self) -> None:
        state = self.state
        if state == "open":
            ev = ViolationEvent(Violation.CIRCUIT_OPEN, "request rejected while circuit open", self._clock())
            self.events.append(ev)
            raise CircuitOpen(str(ev))


class CancellationToken:
    """Cooperative cancellation flag checked before and during dispatch."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cancelled = False

    def cancel(self) -> None:
        with self._lock:
            self._cancelled = True

    @property
    def cancelled(self) -> bool:
        with self._lock:
            return self._cancelled

    def check(self) -> None:
        if self.cancelled:
            raise RequestCancelled("request cancelled")


class ResidencyController:
    """Composition point: guard + affinity + attribution + queue + leases +
    transitions + circuit breaker, with a guarded request dispatch used by the
    production request path (Issue #60: library-only is not integration)."""

    def __init__(
        self,
        *,
        budget_mib: int,
        ttl_seconds: float,
        queue_maxsize: int,
        clock: Clock = _monotonic,
        breaker_threshold: int = 5,
        breaker_cooldown_seconds: float = 60.0,
        default_queue_deadline_seconds: float | None = None,
        default_lease_wait_seconds: float | None = None,
        strict: bool = False,
        max_admission_retries: int = 2,
        ready_check: Callable[[str], bool] | None = None,
    ) -> None:
        if max_admission_retries < 0:
            raise ValueError("max_admission_retries must be >= 0")
        self.guard = ModelResidencyGuard(clock=clock)
        self.affinity = ModelAffinity()
        self.attribution = RequestAttribution(clock=clock)
        self.queue = BoundedModelQueue(queue_maxsize, clock=clock)
        self.leases = GpuLease(budget_mib, ttl_seconds, clock=clock)
        self.transitions = TransitionController(clock=clock)
        self.breaker = CircuitBreaker(breaker_threshold, breaker_cooldown_seconds, clock=clock)
        self._aliases: dict[str, tuple[str, str | None]] = {}
        self._fingerprints: dict[str, str] = {}
        self._clock = clock
        self._default_queue_deadline = default_queue_deadline_seconds
        self._default_lease_wait = default_lease_wait_seconds
        self._strict = strict
        self._max_admission_retries = max_admission_retries
        self._ready_check = ready_check
        self._pending: tuple[str, str] | None = None
        self._draining = False
        self._active_requests = 0
        self._resident: str | None = None
        self._lock = threading.RLock()
        self.events_extra: list[ViolationEvent] = []

    @property
    def resident_model(self) -> str | None:
        with self._lock:
            return self._resident

    def set_resident(self, model: str) -> None:
        """Declare the model currently loaded in production at bootstrap."""
        with self._lock:
            self.guard.authorize_load(model)
            self._resident = model

    # -- aliases with effective-configuration fingerprints (Issue #60 item 4) --

    def register_model_fingerprint(self, model: str, fingerprint: str) -> None:
        if not fingerprint:
            raise ValueError("fingerprint must be a non-empty string")
        self._fingerprints[model] = fingerprint

    def register_alias(self, alias: str, canonical: str, fingerprint: str | None = None) -> None:
        """Declare that ``alias`` is served by ``canonical`` (explicit only).

        Fail-closed (Issue #60 P0-04): the canonical model must have a
        registered verified fingerprint, and the alias must match it (or omit
        it, inheriting the canonical one). An alias without a verified
        canonical identity is rejected — identical adapter bytes alone never
        establish identical effective configurations.
        """
        canonical_fp = self._fingerprints.get(canonical)
        if canonical_fp is None:
            ev = ViolationEvent(
                Violation.ALIAS_FINGERPRINT_MISMATCH,
                f"alias {alias} -> {canonical} rejected: canonical has no verified fingerprint",
                self._clock(),
            )
            self.events_extra.append(ev)
            raise AliasMismatch(str(ev))
        if fingerprint is not None and fingerprint != canonical_fp:
            ev = ViolationEvent(
                Violation.ALIAS_FINGERPRINT_MISMATCH,
                f"alias {alias} -> {canonical} fingerprint mismatch",
                self._clock(),
            )
            self.events_extra.append(ev)
            raise AliasMismatch(str(ev))
        self._aliases[alias] = (canonical, canonical_fp)

    def resolve_alias(self, model: str) -> str:
        entry = self._aliases.get(model)
        return entry[0] if entry else model

    def verify_alias(self, alias: str, fingerprint: str | None) -> bool:
        entry = self._aliases.get(alias)
        if entry is None:
            return False
        canonical, alias_fp = entry
        canonical_fp = self._fingerprints.get(canonical)
        if canonical_fp is None or alias_fp != canonical_fp:
            return False
        return fingerprint is None or fingerprint == canonical_fp

    # -- guarded dispatch (production request path entry point) --

    def dispatch(
        self,
        *,
        request_id: str,
        session_id: str,
        workload: str,
        model: str,
        execute: Callable[[], T],
        token: CancellationToken | None = None,
        vram_mib: int = 0,
        lease_wait_seconds: float | None = None,
    ) -> T:
        """Run ``execute`` under full residency control; reject, never substitute.

        Issue #60 gaps closed here:
        - P0-03: strict mode rejects zero/missing VRAM reservation.
        - P0-04/P1-03: a model switch away from the resident model requires a
          pending one-time approval (replays/expired/unrelated denied).
        - P1-02: GPU admission travels through the bounded fair queue with
          deadlines, cancellation and cleanup.
        - P1-05: drain gate and active-request accounting are atomic.
        - P1-06: bounded retries apply to admission only — ``execute`` is
          never re-run, so retries cannot duplicate backend execution.
        """
        resolved = self.resolve_alias(model)
        if self._strict:
            if vram_mib <= 0:
                raise LeaseDenied("strict residency requires a positive vram_mib reservation")
            if resolved not in self._fingerprints:
                raise UnauthorizedTransition(
                    f"model {resolved} has no verified canonical fingerprint (strict mode)"
                )
        if token is not None:
            token.check()
        # P1-05: drain gate + active accounting under one lock hold.
        with self._lock:
            if self._draining:
                raise DrainTimeout("controller is draining; new requests rejected")
            self._active_requests += 1
        lease = None
        try:
            self.attribution.attribute(
                request_id=request_id, session_id=session_id, workload=workload, model=resolved
            )
            # P1-03 + item B: authorization recorded as a *pending* transition;
            # confirmed resident state changes only after the backend call and
            # readiness verification succeed.
            with self._lock:
                observed_resident = self._resident
            if observed_resident is not None and observed_resident != resolved:
                self.transitions.consume(request_id, observed_resident, resolved)
                self.guard.authorize_unload(observed_resident)
                self.guard.authorize_load(resolved)
                with self._lock:
                    self._pending = (observed_resident, resolved)
            target = self.affinity.resolve(workload, resolved)
            if target != resolved:  # fail-closed: affinity raised or aliased differently
                raise UnauthorizedTransition(f"resolved model changed mid-dispatch: {resolved} -> {target}")
            self.breaker.guard()
            wait = self._default_lease_wait if lease_wait_seconds is None else lease_wait_seconds
            if vram_mib > 0:
                lease = self._acquire_admission(resolved, vram_mib, request_id, token, wait)
                # Item A: revalidate after exclusive admission — another request
                # may have confirmed a different resident model while we waited.
                with self._lock:
                    resident_now = self._resident
                if resident_now != observed_resident and resident_now != resolved:
                    raise TransitionDenied(
                        f"stale transition observation: resident changed to {resident_now} during admission"
                    )
            if token is not None:
                token.check()
            if lease is not None:
                self.leases.set_in_use(lease.token, True, owner=request_id)
            try:
                result = execute()
            finally:
                if lease is not None:
                    self.leases.set_in_use(lease.token, False, owner=request_id)
            self.breaker.record_success()
            with self._lock:
                if self._resident is None:
                    self._resident = resolved
                    self.guard.authorize_load(resolved)
                elif self._pending is not None and self._pending[1] == resolved:
                    if self._ready_check is not None and not self._ready_check(resolved):
                        raise UnauthorizedTransition(
                            f"backend identity/readiness verification failed for {resolved}; transition rolled back"
                        )
                    # Item B: confirm only now; roll back to the old resident otherwise.
                    self._resident = resolved
                    self._pending = None
            return result
        except Exception:
            self.breaker.record_failure()
            with self._lock:
                self._pending = None  # item B: reconcile/roll back on any failure
            raise
        finally:
            with self._lock:
                self._active_requests -= 1
            if lease is not None:
                self.leases.release(lease.token, owner=request_id)

    def _acquire_admission(
        self,
        model: str,
        vram_mib: int,
        request_id: str,
        token: CancellationToken | None,
        wait: float | None,
    ) -> Lease:
        """Bounded-queue admission then exclusive lease (P1-02 + P1-06).

        Retries cover admission (queue/lease) only; ``execute`` runs at most
        once per dispatch, so a retry can never duplicate backend execution
        or perform an unauthorized model transition.
        """
        attempts = 0
        while True:
            if token is not None and token.cancelled:
                raise RequestCancelled(f"{request_id} cancelled before admission")
            try:
                deadline = None if wait is None else self._clock() + wait
                self.queue.enqueue(model, deadline=deadline, request_id=request_id)
                try:
                    self.queue.admit(request_id, token=token)
                except BaseException:
                    self.queue.cancel(request_id)
                    raise
                return self.leases.acquire(model, vram_mib, owner=request_id, wait_seconds=wait)
            except (LeaseDenied, LeaseWaitTimeout, QueueTimeout):
                attempts += 1
                if attempts > self._max_admission_retries:
                    raise

    # -- drain / rollback orchestration --

    def begin_drain(self) -> None:
        self._draining = True

    def drain(self, timeout_seconds: float, poll_seconds: float = 0.01) -> None:
        """Graceful drain: reject new work, wait (bounded) for active requests."""
        self.begin_drain()
        deadline = self._clock() + timeout_seconds
        while self._active_requests > 0:
            if self._clock() >= deadline:
                ev = ViolationEvent(
                    Violation.DRAIN_TIMEOUT, f"drain timed out with {self._active_requests} active", self._clock()
                )
                self.events_extra.append(ev)
                raise DrainTimeout(str(ev))
            time.sleep(poll_seconds)

    def violations(self) -> list[ViolationEvent]:
        out: list[ViolationEvent] = []
        out.extend(self.guard.events)
        out.extend(self.affinity.events)
        out.extend(self.leases.events)
        out.extend(self.queue.events)
        out.extend(self.breaker.events)
        out.extend(self.events_extra)
        return out