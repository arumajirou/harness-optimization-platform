"""J-03 regression: the stop lifecycle must verify release before STOPPED.

Judge repro (judge-repros.py j03) showed phase=stopped while the worker
process was still active: stop_model advanced VERIFYING_RELEASE -> STOPPED
with no verification (the comment admitted "verification port lands here").

Required lifecycle: READY -> DRAINING -> STOPPING -> VERIFYING_RELEASE ->
STOPPED, and STOPPED only when every required release check passes
(process tree, identity, endpoint, GPU ownership reconciliation, lease
release). A surviving process must NOT report STOPPED, must NOT release its
GPU lease, must enter FAILED with preserved forensic evidence, and the stop
path must not repeatedly kill unrelated processes.

CPU-only, deterministic fakes; no real processes.
"""

import pytest
from test_runtime_supervisor import FakeClock, FakeSystemd

from optimizer_platform.infrastructure.persistence.lease_store import SqliteLeaseStore
from optimizer_platform.modules.operations.gpu_lease_store import PersistentGpuLease
from optimizer_platform.modules.operations.model_registry import (
    AdapterEntry,
    ModelEntry,
    ModelRegistry,
)
from optimizer_platform.modules.operations.runtime_state import (
    LifecycleState,
    RuntimeStateStore,
    WorkerIdentity,
)
from optimizer_platform.modules.operations.runtime_supervisor import (
    RuntimeSupervisor,
    SupervisorError,
    worker_unit,
)
from optimizer_platform.modules.operations.runtime_verification import (
    VerificationResult,
)


class StubbornWorkers(FakeSystemd):
    """systemd stop fails / the process survives the stop request."""

    def stop(self, unit):
        self.stops.append(unit)
        # deliberately does NOT discard: the worker process remains active

    def crash(self, unit, signal):  # parity hook with recovery tests
        self.signals = getattr(self, "signals", [])
        self.signals.append((signal, unit))


class FailingGpuVerifier:
    """Explicit GpuReleaseVerificationPort double: reports reconciliation failure."""

    def verify_release(self, **kwargs):
        return VerificationResult(
            passed=False,
            checks={"ownership_reconciled": False, "lease_released": True},
            evidence="gpu memory still attributed to qwen4",
        )


def _registry():
    reg = ModelRegistry()
    reg.register(ModelEntry(name="qwen4", sha256="a" * 64, vram_mib=8192, startup_timeout_seconds=60.0))
    reg.register(
        ModelEntry(
            name="qwen4-v2",
            sha256="b" * 64,
            vram_mib=8192,
            startup_timeout_seconds=60.0,
            adapters=(AdapterEntry("lora-x", "c" * 64),),
        )
    )
    return reg


def _supervisor(tmp_path, *, workers=None, clock=None, lease=True, **kw):
    workers = workers or FakeSystemd()
    clock = clock or FakeClock()
    store = SqliteLeaseStore(tmp_path / "lease.sqlite3") if lease else None
    lease_mgr = (
        PersistentGpuLease(store, budget_mib=16384, ttl_seconds=60.0, clock=clock)
        if store is not None
        else None
    )
    sup = RuntimeSupervisor(
        registry=_registry(),
        lease=lease_mgr,
        state_store=RuntimeStateStore(tmp_path / "state.json"),
        workers=workers,
        clock=clock,
        **kw,
    )
    return sup, workers, lease_mgr


# -- stop verification with a recorded WorkerIdentity (J-02 x J-03 interaction) --

def _identity():
    return WorkerIdentity(
        unit_name=worker_unit("qwen4"),
        pid=4242,
        process_start_ticks=100,
        boot_id="boot-a",
        cgroup="/sys/fs/cgroup/system.slice/model-worker@qwen4.service",
        endpoint="http://127.0.0.1:8080",
        config_hash="a" * 64,
    )


def test_stop_with_recorded_identity_stubborn_worker_does_not_crash(tmp_path):
    sup, _workers, _ = _supervisor(tmp_path, workers=StubbornWorkers())
    sup.ensure_model("qwen4")
    sup.record_worker_identity("qwen4", _identity())
    sup.stop_model("qwen4")
    status = sup.status()
    assert status["phase"] == LifecycleState.FAILED.value
    assert status["last_error"]  # evidence preserved, no AttributeError


def test_stop_with_recorded_identity_and_proc_table_verifies(tmp_path):
    obs = {
        "pid": 4242,
        "start_ticks": 100,
        "boot_id": "boot-a",
        "cgroup": "/sys/fs/cgroup/system.slice/model-worker@qwen4.service",
        "cmd_fingerprint": "a" * 64,
    }
    sup, _workers, _ = _supervisor(tmp_path, proc_table=lambda u: obs)
    sup.ensure_model("qwen4")
    sup.record_worker_identity("qwen4", _identity())
    sup.stop_model("qwen4")  # FakeSystemd stops the unit; identity verifies
    assert sup.status()["phase"] == LifecycleState.STOPPED.value


def test_stop_with_recorded_identity_without_observation_fails_closed(tmp_path):
    """Identity recorded but no observation available: the identity checks
    cannot pass — fail closed instead of assuming release."""
    sup, _workers, _ = _supervisor(tmp_path)
    sup.ensure_model("qwen4")
    sup.record_worker_identity("qwen4", _identity())
    sup.stop_model("qwen4")
    assert sup.status()["phase"] == LifecycleState.FAILED.value
    assert "pid_identity" in (sup.status()["last_error"] or "")


def test_stubborn_worker_never_reports_stopped(tmp_path):
    workers = StubbornWorkers()
    sup, workers, lease_mgr = _supervisor(tmp_path, workers=workers)
    sup.ensure_model("qwen4")
    unit = worker_unit("qwen4")
    token = sup.status()["lease_token"]
    assert token is not None  # lease acquired on ensure
    sup.stop_model("qwen4")
    status = sup.status()
    # STOPPED is not allowed while the process lives
    assert status["phase"] == LifecycleState.FAILED.value
    assert status["resident_model"] == "qwen4"  # still resident, not silently dropped
    assert workers.is_active(unit)
    # forensic evidence preserved
    assert status["last_error"] and "qwen4" in status["last_error"]
    # the GPU lease of the live process is NOT released
    assert token in lease_mgr.active()
    # no repeated kill attempts against unrelated processes
    assert workers.stops.count(unit) == 1


def test_verified_stop_releases_lease_and_reaches_stopped(tmp_path):
    sup, _workers, lease_mgr = _supervisor(tmp_path)
    sup.ensure_model("qwen4")
    token = sup.status()["lease_token"]
    sup.stop_model("qwen4")
    status = sup.status()
    assert status["phase"] == LifecycleState.STOPPED.value
    assert status["resident_model"] is None
    assert token not in lease_mgr.active()
    assert status["last_error"] is None


def test_gpu_release_verification_failure_blocks_stopped(tmp_path):
    sup, _workers, _lease_mgr = _supervisor(tmp_path, gpu_release_verifier=FailingGpuVerifier())
    sup.ensure_model("qwen4")
    sup.stop_model("qwen4")
    status = sup.status()
    assert status["phase"] == LifecycleState.FAILED.value
    assert "gpu" in (status["last_error"] or "").lower()


def test_switch_model_verifies_old_worker_stop(tmp_path):
    """switch_model shares the stop path: an unverified old worker must block
    the switch into FAILED without starting the new model."""
    workers = StubbornWorkers()
    sup, workers, _ = _supervisor(tmp_path, workers=workers)
    sup.ensure_model("qwen4")
    sup.transitions.authorize(frm="qwen4", to="qwen4-v2", approver="op", reason="r", request_id=None)
    with pytest.raises(SupervisorError):
        sup.switch_model("qwen4-v2")
    status = sup.status()
    assert status["phase"] == LifecycleState.FAILED.value
    assert status["resident_model"] == "qwen4"
    assert not workers.is_active(worker_unit("qwen4-v2"))  # new model never started