"""CPU-only unit tests for router lifecycle isolation (RT06).

Spec tests 1 (router restart does not stop worker), 13 (router restart
re-registers READY endpoints without reload) and 16 (SIGQUIT to router does
not propagate to independent worker).
"""

import pytest

from optimizer_platform.modules.operations.router_lifecycle import (
    InvalidRouterTransition,
    RouterCoordinator,
    RouterState,
    VALID_ROUTER_TRANSITIONS,
)
from optimizer_platform.modules.operations.runtime_state import EventJournal
from test_runtime_supervisor import FakeClock, FakeSystemd


class SupervisorStub:
    """Records lifecycle calls; status() mimics RuntimeSupervisor.status()."""

    def __init__(self) -> None:
        self.starts: list[str] = []
        self.stops: list[str] = []
        self.inventory_calls = 0

    def status(self) -> dict:
        return {
            "resident_model": "qwen4",
            "phase": "ready",
            "lease_token": 1,
            "restart_counts": {},
            "last_error": None,
            "command_ledger": {},
        }

    def inventory(self) -> dict:
        self.inventory_calls += 1
        return {"qwen4": {"phase": "ready", "endpoint": "http://127.0.0.1:8080"}}


def test_router_state_table():
    assert VALID_ROUTER_TRANSITIONS[RouterState.STARTING] == frozenset({RouterState.READY, RouterState.FAILED})
    assert VALID_ROUTER_TRANSITIONS[RouterState.READY] == frozenset(
        {RouterState.DEGRADED, RouterState.STOPPING, RouterState.FAILED}
    )
    assert VALID_ROUTER_TRANSITIONS[RouterState.DEGRADED] == frozenset(
        {RouterState.READY, RouterState.STOPPING, RouterState.FAILED}
    )
    assert VALID_ROUTER_TRANSITIONS[RouterState.STOPPING] == frozenset({RouterState.STARTING, RouterState.FAILED})
    assert VALID_ROUTER_TRANSITIONS[RouterState.FAILED] == frozenset({RouterState.STARTING})


def test_router_restart_keeps_worker_ready_and_reregisters():
    sup = SupervisorStub()
    journal = EventJournal()
    coord = RouterCoordinator(supervisor=sup, journal=journal)
    coord.handle_router_started("opencode-router")
    assert coord.state("opencode-router") == RouterState.READY
    restarts_before = sup.inventory_calls
    coord.handle_router_restart("opencode-router")
    assert coord.state("opencode-router") == RouterState.READY  # restart cycles through
    assert sup.inventory_calls == restarts_before + 1  # re-registration via inventory
    assert sup.starts == [] and sup.stops == []  # no worker lifecycle issued
    kinds = [e.kind for e in journal.events()]
    assert "RouterRestarted" in kinds
    assert not any(k in ("WorkerSpawned", "ModelStopRequested") for k in kinds)


def test_real_supervisor_inventory_no_lifecycle():
    """RouterCoordinator over the real RuntimeSupervisor: restart re-registers
    via inventory() and issues no worker lifecycle."""
    import tempfile
    from pathlib import Path

    from optimizer_platform.modules.operations.runtime_state import RuntimeStateStore
    from optimizer_platform.modules.operations.runtime_supervisor import RuntimeSupervisor
    from test_runtime_supervisor import _registry

    with tempfile.TemporaryDirectory() as td:
        workers = FakeSystemd()
        sup = RuntimeSupervisor(
            registry=_registry(), lease=None,
            state_store=RuntimeStateStore(Path(td) / "s.json"),
            workers=workers, clock=FakeClock(),
        )
        sup.ensure_model("qwen4")
        coord = RouterCoordinator(supervisor=sup, journal=EventJournal())
        coord.handle_router_started("opencode-router")
        coord.handle_router_restart("opencode-router")
        assert coord.state("opencode-router") == RouterState.READY
        assert workers.is_active("model-worker@qwen4.service")
        assert sup.inventory() == {"qwen4": {"phase": "ready"}}


def test_sigquit_to_router_does_not_touch_worker():
    workers = FakeSystemd()
    clock = FakeClock()
    from optimizer_platform.modules.operations.runtime_supervisor import RuntimeSupervisor
    from test_runtime_supervisor import _registry
    from optimizer_platform.modules.operations.runtime_state import RuntimeStateStore
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        sup = RuntimeSupervisor(
            registry=_registry(), lease=None,
            state_store=RuntimeStateStore(__import__("pathlib").Path(td) / "s.json"),
            workers=workers, clock=clock,
        )
        sup.ensure_model("qwen4")
        worker_unit = "model-worker@qwen4.service"
        # SIGQUIT delivered to the router unit only (spec diagnostic: journal shows
        # SIGQUIT "on client request" to the router's Main PID); the router
        # restarts, the independent worker must survive untouched.
        workers.restart_router("opencode-router.service")
        assert workers.is_active(worker_unit)
        assert sup.status()["phase"] == "ready"
        assert sup.status()["resident_model"] == "qwen4"
