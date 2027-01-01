"""Worker ownership verification: PID-reuse safety, boot-id binding, cgroup isolation.

Implements Issue #60 spec invariants: identity is never PID alone (boot-id +
PID + start ticks + cgroup must all match), unknown observations fail closed
into quarantine (never FREE), and the router cgroup must contain no model
worker descendants. Domain is stdlib-only; the process table is injected.
"""

from __future__ import annotations

from dataclasses import dataclass

from .runtime_state import WorkerIdentity


@dataclass(frozen=True)
class ProcessObservation:
    pid: int
    start_ticks: int
    boot_id: str
    cgroup: str
    cmd_fingerprint: str


@dataclass(frozen=True)
class OwnershipResult:
    matched: bool
    quarantine: bool
    reason: str


def verify_ownership(identity: WorkerIdentity, observation: ProcessObservation | None) -> OwnershipResult:
    """Compare desired identity against observed process; fail closed."""
    if observation is None:
        return OwnershipResult(matched=False, quarantine=True, reason="unknown observation")
    if observation.pid != identity.pid:
        return OwnershipResult(matched=False, quarantine=False, reason="pid_mismatch")
    if observation.start_ticks != identity.process_start_ticks:
        return OwnershipResult(matched=False, quarantine=False, reason="pid_reuse")
    if observation.boot_id != identity.boot_id:
        return OwnershipResult(matched=False, quarantine=False, reason="boot_id_mismatch")
    if observation.cgroup != identity.cgroup:
        return OwnershipResult(matched=False, quarantine=False, reason="cgroup_mismatch")
    return OwnershipResult(matched=True, quarantine=False, reason="")


def find_cgroup_violations(
    router_cgroup: str,
    members: dict[str, set[int]],
    worker_pids: set[int],
) -> list[int]:
    """Worker PIDs observed inside the router cgroup or any descendant scope."""
    violating: set[int] = set()
    for cgroup, pids in members.items():
        if cgroup == router_cgroup or cgroup.startswith(router_cgroup + "/"):
            violating |= pids & worker_pids
    return sorted(violating)
