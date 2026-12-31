"""CPU-only unit tests for the Runtime Supervisor core (runtime hardening Task 4).

Deterministic: FakeClock, FakeSystemd worker control, no real processes.
"""

import threading

import pytest

from optimizer_platform.modules.operations.model_registry import (
    AdapterEntry,
    ModelEntry,
    ModelRegistry,
)
from optimizer_platform.modules.operations.model_residency import TransitionDenied
from optimizer_platform.modules.operations.runtime_state import (
    LifecycleState,
    RuntimeStateStore,
)
from optimizer_platform.modules.operations.runtime_supervisor import (
    RuntimeSupervisor,
    SupervisorError,
    worker_unit,
)


class FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0
        self._lock = threading.Lock()

    def __call__(self) -> float:
        with self._lock:
            return self.t

    def advance(self, dt: float) -> None:
        with self._lock:
            self.t += dt


class FakeSystemd:
    """WorkerControl double: records lifecycle calls; routers are separate units."""

    def __init__(self) -> None:
        self.active: set[str] = set()
        self.starts: list[str] = []
        self.stops: list[str] = []
        self._lock = threading.Lock()

    def start(self, unit: str) -> None:
        with self._lock:
            self.starts.append(unit)
            self.active.add(unit)

    def stop(self, unit: str) -> None:
        with self._lock:
            self.stops.append(unit)
            self.active.discard(unit)

    def is_active(self, unit: str) -> bool:
        with self._lock:
            return unit in self.active

    def restart_router(self, router: str = "opencode-router.service") -> None:
        # router restart touches only the router unit — never a worker
        self.stop(router)
        self.start(router)


def _registry() -> ModelRegistry:
    reg = ModelRegistry()
    reg.register(ModelEntry(name="qwen4", sha256="a" * 64, vram_mib=8192, startup_timeout_seconds=60.0))
    reg.register(
        ModelEntry(
            name="qwen4-v2",
            sha256="b" * 64,
            vram_mib=8192,
            startup_timeout_seconds=60.0,
            adapters=(AdapterEntry(name="lora-x", sha256="c" * 64),),
        )
    )
    return reg


def _supervisor(tmp_path, clock=None, workers=None):
    clock = clock or FakeClock()
    workers = workers or FakeSystemd()
    sup = RuntimeSupervisor(
        registry=_registry(),
        lease=None,  # lifecycle-only tests; lease manager exercised in Tasks 2/5
        state_store=RuntimeStateStore(tmp_path / "state.json"),
        workers=workers,
        clock=clock,
    )
    return sup, workers, clock


def test_ensure_starts_worker_and_persists(tmp_path):
    sup, workers, _ = _supervisor(tmp_path)
    assert sup.ensure_model("qwen4") == "qwen4"
    assert workers.is_active(worker_unit("qwen4"))
    assert sup.status()["resident_model"] == "qwen4"
    assert sup.status()["phase"] == LifecycleState.READY.value


def test_ensure_unknown_model_rejected(tmp_path):
    sup, workers, _ = _supervisor(tmp_path)
    with pytest.raises(SupervisorError):
        sup.ensure_model("ghost")
    assert workers.starts == []


def test_ensure_idempotent_under_concurrency(tmp_path):
    sup, workers, _ = _supervisor(tmp_path)
    results: list[str] = []
    barrier = threading.Barrier(2)

    def worker():
        barrier.wait()
        results.append(sup.ensure_model("qwen4"))

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == ["qwen4", "qwen4"]
    assert workers.starts.count(worker_unit("qwen4")) == 1


def test_ensure_twice_does_not_restart(tmp_path):
    sup, workers, _ = _supervisor(tmp_path)
    sup.ensure_model("qwen4")
    sup.ensure_model("qwen4")
    assert workers.starts.count(worker_unit("qwen4")) == 1


def test_router_restart_keeps_worker_active(tmp_path):
    sup, workers, _ = _supervisor(tmp_path)
    sup.ensure_model("qwen4")
    workers.restart_router("opencode-router.service")
    workers.restart_router("hermes-router.service")
    assert workers.is_active(worker_unit("qwen4"))
    assert sup.status()["phase"] == LifecycleState.READY.value
    assert sup.status()["resident_model"] == "qwen4"


def test_stop_is_idempotent_and_drains(tmp_path):
    sup, workers, _ = _supervisor(tmp_path)
    sup.ensure_model("qwen4")
    assert sup.stop_model("qwen4") == "qwen4"
    assert not workers.is_active(worker_unit("qwen4"))
    assert sup.stop_model("qwen4") == "qwen4"  # idempotent
    assert workers.stops.count(worker_unit("qwen4")) == 1
    assert sup.status()["phase"] == LifecycleState.STOPPED.value


def test_switch_requires_one_time_approval(tmp_path):
    sup, workers, _ = _supervisor(tmp_path)
    sup.ensure_model("qwen4")
    with pytest.raises(TransitionDenied):
        sup.switch_model("qwen4-v2")
    # worker of the old model still active, nothing stopped
    assert workers.is_active(worker_unit("qwen4"))
    assert workers.stops == []

    sup.transitions.authorize(
        frm="qwen4", to="qwen4-v2", approver="operator", reason="test switch", request_id=None
    )
    assert sup.switch_model("qwen4-v2") == "qwen4-v2"
    assert sup.status()["resident_model"] == "qwen4-v2"
    assert workers.is_active(worker_unit("qwen4-v2"))
    assert not workers.is_active(worker_unit("qwen4"))


def test_switch_rejects_unknown_target(tmp_path):
    sup, _, _ = _supervisor(tmp_path)
    sup.ensure_model("qwen4")
    sup.transitions.authorize(frm="qwen4", to="ghost", approver="op", reason="r")
    with pytest.raises(SupervisorError):
        sup.switch_model("ghost")


def test_concurrent_requests_two_workloads(tmp_path):
    sup, _, _ = _supervisor(tmp_path)
    sup.ensure_model("qwen4")
    out: dict[str, str] = {}

    def call(workload: str, request_id: str):
        out[workload] = sup.dispatch(
            request_id=request_id,
            session_id=f"s-{workload}",
            workload=workload,
            model="qwen4",
            execute=lambda: f"ok-{workload}",
        )

    threads = [
        threading.Thread(target=call, args=("hermes", "r1")),
        threading.Thread(target=call, args=("opencode", "r2")),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert out == {"hermes": "ok-hermes", "opencode": "ok-opencode"}


def test_dispatch_unknown_model_rejected(tmp_path):
    sup, _, _ = _supervisor(tmp_path)
    with pytest.raises(SupervisorError):
        sup.dispatch(
            request_id="r9", session_id="s", workload="w", model="ghost", execute=lambda: "x"
        )
