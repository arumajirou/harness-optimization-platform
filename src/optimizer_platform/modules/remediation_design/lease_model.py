"""Lease model: PR69_INTEGRATION_PLAN.md §2 (fail-closed lease semantics).

Identity of a lease holder is (owner, pid, start_time) plus boot_id. PID alone
never decides liveness. Previous-boot records are reclaimable even before
expiry; an expired same-boot record whose recorded process is still alive is a
PidReusedError (fail-closed).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class LeaseRecord:
    owner: str
    pid: int
    start_time: str
    boot_id: str
    expires_at: float


@dataclass(frozen=True)
class LeaseAcquireResult:
    owner: str
    renewed: bool
    reclaimed: bool


class LeaseHeldError(Exception):
    """Another owner holds a valid lease."""


class PidReusedError(Exception):
    """Expired lease whose recorded process identity is still alive."""


def acquire(
    record: LeaseRecord,
    *,
    owner: str,
    pid: int,
    start_time: str,
    now: float,
    boot_id: str,
    process_alive: Callable[[int], bool],
) -> LeaseAcquireResult:
    if record.boot_id != boot_id:
        # previous boot: that process cannot exist in this boot -> reclaim
        return LeaseAcquireResult(owner=owner, renewed=False, reclaimed=True)

    same_owner = (
        record.owner == owner
        and record.pid == pid
        and record.start_time == start_time
    )
    if now < record.expires_at:
        if same_owner:
            return LeaseAcquireResult(owner=owner, renewed=True, reclaimed=False)
        raise LeaseHeldError(
            f"lease held by {record.owner!r} (pid {record.pid}) until {record.expires_at}"
        )

    # expired, same boot: recorded process identity decides
    if process_alive(record.pid):
        raise PidReusedError(
            f"recorded process pid={record.pid} start={record.start_time} still alive"
        )
    return LeaseAcquireResult(owner=owner, renewed=False, reclaimed=True)