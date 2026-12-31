"""Router lifecycle as an aggregate separate from the model lifecycle (RT06).

Spec invariant: a router restart transitions *router* state only, re-registers
READY worker endpoints from the supervisor inventory, and never issues worker
lifecycle commands (no spawn/stop/reload). Router state machine per spec §2:
``STARTING/READY/DEGRADED/STOPPING/FAILED`` with restart cycling
``READY→STOPPING→STARTING→READY``.
"""

from __future__ import annotations

from enum import Enum

from .runtime_state import EventJournal


class RouterState(str, Enum):
    STARTING = "starting"
    READY = "ready"
    DEGRADED = "degraded"
    STOPPING = "stopping"
    FAILED = "failed"


VALID_ROUTER_TRANSITIONS: dict[RouterState, frozenset[RouterState]] = {
    RouterState.STARTING: frozenset({RouterState.READY, RouterState.FAILED}),
    RouterState.READY: frozenset({RouterState.DEGRADED, RouterState.STOPPING, RouterState.FAILED}),
    RouterState.DEGRADED: frozenset({RouterState.READY, RouterState.STOPPING, RouterState.FAILED}),
    RouterState.STOPPING: frozenset({RouterState.STARTING, RouterState.FAILED}),
    RouterState.FAILED: frozenset({RouterState.STARTING}),
}


class InvalidRouterTransition(Exception):
    pass


class RouterCoordinator:
    def __init__(self, supervisor, journal: EventJournal | None = None) -> None:
        self._supervisor = supervisor
        self._journal = journal or EventJournal()
        self._states: dict[str, RouterState] = {}

    def state(self, name: str) -> RouterState | None:
        return self._states.get(name)

    def _transition(self, name: str, to: RouterState) -> None:
        cur = self._states.get(name)
        if cur is not None and to not in VALID_ROUTER_TRANSITIONS[cur]:
            raise InvalidRouterTransition(f"router {name}: {cur.value} -> {to.value} not allowed")
        self._states[name] = to

    def handle_router_started(self, name: str) -> None:
        """Router unit started: STARTING → READY (no worker lifecycle)."""
        self._states.setdefault(name, RouterState.STARTING)
        cur = self._states[name]
        if cur is RouterState.STARTING:
            self._transition(name, RouterState.READY)
        elif cur in (RouterState.STOPPING, RouterState.FAILED):
            self._transition(name, RouterState.STARTING)
            self._transition(name, RouterState.READY)

    def handle_router_restart(self, name: str) -> dict:
        """Router restart: cycle router state, re-register endpoints, never touch workers."""
        cur = self._states.get(name)
        if cur in (RouterState.READY, RouterState.DEGRADED):
            self._transition(name, RouterState.STOPPING)
        if self._states.get(name) in (RouterState.STOPPING, RouterState.FAILED):
            self._transition(name, RouterState.STARTING)
        self._states.setdefault(name, RouterState.STARTING)
        self._transition(name, RouterState.READY)
        inventory = self._supervisor.inventory()
        self._journal.append(
            "RouterRestarted",
            model_id=",".join(sorted(inventory)),
            routers=[name],
            re_registered=sorted(inventory),
        )
        return inventory

    def mark_degraded(self, name: str) -> None:
        self._transition(name, RouterState.DEGRADED)

    def mark_failed(self, name: str) -> None:
        self._transition(name, RouterState.FAILED)
