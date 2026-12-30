"""GPU lease policy for benchmark campaigns: pure decision logic.

One 16 GB card means exactly one inference workload.  The worker acquires an
exclusive lease before the grace period and holds it for the campaign; a
competing client is refused, never queued into an infinite retry.  Stale
leases (holder gone, pid reused, expired with an independent wedge verdict)
are recovered in bounded ways; an unknown probe is never FREE.  No filesystem,
no flock, no GPU here: the integration layer injects observations.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, asdict
from typing import Any

FLOCK_FREE = "FREE"
FLOCK_HELD = "HELD"
FLOCK_UNKNOWN = "UNKNOWN"

ACQUIRE = "ACQUIRE"
REFUSE = "REFUSE"
TAKEOVER = "TAKEOVER"

HolderAlive = Callable[["LeaseHolder"], bool]


@dataclass(frozen=True)
class LeaseHolder:
    """Who holds the lease: process identity plus campaign bookkeeping."""

    pid: int
    ppid: int
    starttime: int
    cgroup: str | None
    exe: str | None
    campaign: str
    acquired_at: float
    expires_at: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> LeaseHolder:
        return cls(
            int(d["pid"]),
            int(d["ppid"]),
            int(d["starttime"]),
            d.get("cgroup"),
            d.get("exe"),
            str(d["campaign"]),
            float(d["acquired_at"]),
            float(d["expires_at"]),
        )


@dataclass(frozen=True)
class LeaseObservation:
    """What the integration layer saw: flock state plus durable metadata."""

    flock_state: str
    flock_holders: tuple[int, ...] = ()
    metadata: LeaseHolder | None = None


@dataclass(frozen=True)
class AcquireDecision:
    allowed: bool
    action: str  # ACQUIRE | REFUSE | TAKEOVER
    reason: str


def decide_acquire(
    observation: LeaseObservation,
    *,
    now: float,
    self_pid: int,
    ttl: float,
    holder_alive: HolderAlive,
    wedged_verdict: bool = False,
) -> AcquireDecision:
    """Policy for acquiring the exclusive GPU lease.

    Order matters and never assumes: an UNKNOWN probe is refused, another
    process's flock is refused, our own flock is an idempotent acquire, and a
    stale or expired holder is taken over only when the identity oracle or an
    independent wedge verdict says so.
    """
    if observation.flock_state == FLOCK_UNKNOWN:
        return AcquireDecision(False, REFUSE,
                               "lease probe UNKNOWN; never treated as FREE")
    if self_pid in observation.flock_holders:
        return AcquireDecision(True, ACQUIRE,
                               "we already hold the lease (idempotent acquire)")
    if observation.flock_holders:
        others = ", ".join(str(p) for p in observation.flock_holders)
        return AcquireDecision(False, REFUSE,
                               f"GPU lease held by other process(es): {others}")
    meta = observation.metadata
    if meta is None:
        return AcquireDecision(True, ACQUIRE,
                               "no holder recorded; exclusive GPU slot is free")
    if not holder_alive(meta):
        return AcquireDecision(True, TAKEOVER,
                               "stale lease: recorded holder is gone (dead or pid reused)")
    if now < meta.expires_at:
        return AcquireDecision(False, REFUSE,
                               "metadata says holder alive but flock absent; "
                               "refusing in the safe direction")
    if wedged_verdict:
        return AcquireDecision(True, TAKEOVER,
                               "lease expired and the independent watchdog "
                               "declared the holder wedged")
    return AcquireDecision(False, REFUSE,
                           "lease expired but holder still alive; only the "
                           "independent watchdog may declare a wedge")


def revalidate_before_stop(
    observation: LeaseObservation,
    *,
    expected: LeaseHolder,
    holder_alive: HolderAlive,
) -> tuple[bool, str]:
    """May the lease holder stop the service now?  Empty reason means yes.

    Re-checks both layers before any destructive action: we still hold the
    flock, the durable metadata still names us, and we are still alive.
    """
    if expected.pid not in observation.flock_holders:
        return False, "we no longer hold the GPU lease flock"
    meta = observation.metadata
    if meta is None:
        return False, "lease metadata missing; ownership cannot be confirmed"
    if meta != expected:
        return False, "lease metadata no longer matches the expected holder"
    if not holder_alive(expected):
        return False, "expected holder is no longer alive"
    return True, ""