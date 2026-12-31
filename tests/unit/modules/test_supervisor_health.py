"""CPU-only unit tests for readiness gating and request-path semantics (RT07).

Spec tests 7 (client disconnect cancels only), 8 (timeout != worker death),
9 (READY requires inference probe), 18 (drain deadline, no lease leak).
"""

import sqlite3
import threading

import pytest
from test_runtime_supervisor import FakeClock, FakeSystemd, _registry
from test_runtime_supervisor_recovery import PersistentGpuLease, SqliteLeaseStore

from optimizer_platform.modules.operations.model_residency import (
    DrainTimeout,
    RequestCancelled,
)
from optimizer_platform.modules.operations.runtime_state import RuntimeStateStore
from optimizer_platform.modules.operations.runtime_supervisor import (
    RuntimeSupervisor,
    SupervisorError,
    worker_unit,
)


def _setup(tmp_path, *, health=None, lease=True, drain_timeout=0.05, clock=None):
    clock = clock or FakeClock()
    workers = FakeSystemd()
    store = SqliteLeaseStore(tmp_path / "lease.sqlite3") if lease else None
    sup = RuntimeSupervisor(
        registry=_registry(),
        lease=PersistentGpuLease(store, budget_mib=16384, ttl_seconds=60.0, clock=clock) if store else None,
        state_store=RuntimeStateStore(tmp_path / "state.json"),
        workers=workers,
        clock=clock,
        health=health,
        drain_timeout_seconds=drain_timeout,
    )
    return sup, workers, clock, store


class Probe:
    def __init__(self, ok: bool) -> None:
        self.ok = ok

    def wait_ready(self, model: str) -> bool:
        return self.ok


def test_ready_requires_inference_probe(tmp_path):
    sup, workers, _, _ = _setup(tmp_path, health=Probe(False))
    with pytest.raises(SupervisorError):
        sup.ensure_model("qwen4")
    assert sup.status()["phase"] == "failed"  # not READY without probe pass
    assert workers.is_active(worker_unit("qwen4"))  # unit was started; failure recorded


def test_ready_when_probe_passes(tmp_path):
    sup, _, _, _ = _setup(tmp_path, health=Probe(True))
    sup.ensure_model("qwen4")
    assert sup.status()["phase"] == "ready"


def test_timeout_does_not_kill_worker(tmp_path):
    sup, workers, _, _ = _setup(tmp_path)
    sup.ensure_model("qwen4")

    def explode():
        raise TimeoutError("inference deadline")

    with pytest.raises(TimeoutError):
        sup.dispatch(
            request_id="r1", session_id="s1", workload="hermes",
            model="qwen4", execute=explode,
        )
    assert workers.is_active(worker_unit("qwen4"))
    assert sup.status()["phase"] == "ready"  # timeout != worker death


def test_client_disconnect_cancels_only_request(tmp_path):
    from optimizer_platform.modules.operations.model_residency import CancellationToken

    sup, workers, _, _ = _setup(tmp_path)
    sup.ensure_model("qwen4")
    token = CancellationToken()
    token.cancel()
    with pytest.raises(RequestCancelled):
        sup.dispatch(
            request_id="r2", session_id="s2", workload="opencode",
            model="qwen4", execute=lambda: "never", token=token,
        )
    # model stays loaded; worker untouched
    assert workers.is_active(worker_unit("qwen4"))
    assert sup.status()["phase"] == "ready"
    assert sup.status()["resident_model"] == "qwen4"


def test_drain_deadline_does_not_leak_lease(tmp_path):
    import time

    # real clock: the core drain deadline must actually elapse (FakeClock freezes)
    sup, _workers, _, store = _setup(tmp_path, clock=time.monotonic)
    sup.ensure_model("qwen4")
    release = threading.Event()
    result: list[str] = []

    def slow():
        release.wait(5)
        result.append("done")

    t = threading.Thread(
        target=lambda: result.append(
            str(sup.dispatch(
                request_id="r3", session_id="s3", workload="hermes",
                model="qwen4", execute=slow,
            ))
        )
    )
    t.start()
    # let the request become in-flight
    import time

    time.sleep(0.05)
    with pytest.raises(DrainTimeout):
        sup.stop_model("qwen4")
    # lease must NOT be released while the resource is still held
    assert sup.status()["lease_token"] is not None
    with sqlite3.connect(store.path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM leases").fetchone()[0] == 1

    release.set()
    t.join(5)
    assert sup.stop_model("qwen4") == "qwen4"
    with sqlite3.connect(store.path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM leases").fetchone()[0] == 0
    assert sup.status()["phase"] == "stopped"
