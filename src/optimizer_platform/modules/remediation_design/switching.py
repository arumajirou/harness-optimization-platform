"""Switch coordination: PR69_INTEGRATION_PLAN.md §1/§5/§6.

Switching requires (in order) an idle request registry, a free lease, and a
closed circuit breaker; otherwise every pending switch is blocked fail-closed.
A failed switching sequence never changes the resident and stops at the retry
budget with terminal state BLOCKED (no infinite retry loop).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SwitchRequest:
    session: str
    target: str


@dataclass(frozen=True)
class SwitchDecision:
    session: str
    target: str
    blocked: bool
    reason: str = ""


class SwitchCoordinator:
    """Plans explicit switches; arrival order is preserved."""

    def plan(
        self,
        requests: list[SwitchRequest],
        *,
        resident: str,
        active_requests: int,
        lease_free: bool,
        breaker_open: bool,
    ) -> list[SwitchDecision]:
        decisions: list[SwitchDecision] = []
        for r in requests:
            if breaker_open:
                blocked, reason = True, "breaker_open"
            elif not lease_free:
                blocked, reason = True, "lease_held"
            elif active_requests > 0:
                blocked, reason = True, "in_flight_defer"
            else:
                blocked, reason = False, ""
            decisions.append(SwitchDecision(r.session, r.target, blocked, reason))
        return decisions


class GuardedUnloadGate:
    """C3xC4 pattern: unload only when no request is in flight and the queue is empty."""

    def __init__(self) -> None:
        self._active: list[str] = []
        self._queue: list[str] = []

    def enter(self, req_id: str) -> None:
        self._active.append(req_id)

    def complete(self, req_id: str) -> None:
        self._active.remove(req_id)

    def can_unload(self) -> bool:
        return not self._active and not self._queue

    def enqueue(self, req_id: str) -> None:
        self._queue.append(req_id)

    def next_in_queue(self) -> list[str]:
        """FIFO order is preserved."""
        return list(self._queue)


class RecoveryPlanner:
    """Failed switching never mutates the resident; budget exhaustion -> BLOCKED."""

    def __init__(self, resident: str, retry_budget: int) -> None:
        self._resident = resident
        self._budget = retry_budget
        self._failures = 0

    @property
    def resident(self) -> str:
        return self._resident

    def record_failure(self) -> str:
        self._failures += 1
        return self._resident

    def record_success(self, new_resident: str) -> None:
        self._resident = new_resident

    def should_stop(self) -> bool:
        return self._failures >= self._budget

    def terminal_state(self) -> str:
        return "BLOCKED"