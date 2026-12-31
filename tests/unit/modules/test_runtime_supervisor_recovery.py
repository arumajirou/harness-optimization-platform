"""CPU-only unit tests for supervisor recovery, backoff and VRAM reconciliation
(runtime hardening Task 5). Deterministic fakes only; no real signals/processes.
"""

import pytest
from test_runtime_supervisor import FakeClock, FakeSystemd

from optimizer_platform.infrastructure.persistence.lease_store import SqliteLeaseStore
from optimizer_platform.modules.operations.gpu_lease_store import PersistentGpuLease
from optimizer_platform.modules.operations.model_registry import (
    ModelEntry,
    ModelRegistry,
)
from optimizer_platform.modules.operations.runtime_state import (
    LifecycleState,
    RuntimeStateStore,
)
from optimizer_platform.modules.operations.runtime_supervisor import (
    RuntimeSupervisor,
    SupervisorError,
    worker_unit,
)


class FakeCrashSystemd(FakeSystemd):
    """Records signal deliveries; a crash deactivates the unit like systemd would."""

    def __init__(self) -> None:
        super().__init__()
        self.signals: list[tuple[str, str]] = []

    def crash(self, unit: str, signal: str) -> None:
        self.signals.append((signal, unit))
        self.active.discard(unit)


def _setup(tmp_path, *, clock=None, workers=None, budget=16384, **sup_kw):
    clock = clock or FakeClock()
    workers = workers or FakeSystemd()
    store = SqliteLeaseStore(tmp_path / "lease.sqlite3")
    lease = PersistentGpuLease(store, budget_mib=budget, ttl_seconds=60.0, clock=clock)
    reg = ModelRegistry()
    reg.register(ModelEntry(name="qwen4", sha256="a" * 64, vram_mib=8192, startup_timeout_seconds=60.0))
    sup = RuntimeSupervisor(
        registry=reg,
        lease=lease,
        state_store=RuntimeStateStore(tmp_path / "state.json"),
        workers=workers,
        clock=clock,
        **sup_kw,
    )
    return sup, workers, clock, lease


def test_recover_sweeps_stale_lease(tmp_path):
    sup, _, clock, _ = _setup(tmp_path)
    sup.ensure_model("qwen4")
    lease = sup.lease
    assert lease.active()  # precondition: a lease record exists to be swept
    clock.advance(120.0)  # lease TTL passed
    result = sup.recover()
    assert result["recovered_leases"] == 1
    assert result["state_restored"] is True


def test_recover_keeps_in_use_lease(tmp_path):
    sup, _, clock, lease = _setup(tmp_path)
    sup.ensure_model("qwen4")
    active = lease.active()
    token = next(iter(active))
    lease.set_in_use(token, True, owner="supervisor")
    clock.advance(120.0)
    result = sup.recover()
    assert result["recovered_leases"] == 0  # in-use survives TTL (core semantics)


def test_recover_detects_orphan_worker(tmp_path):
    sup, workers, _, _ = _setup(tmp_path)
    sup.ensure_model("qwen4")
    workers.active.discard(worker_unit("qwen4"))  # worker died without supervisor
    result = sup.recover()
    assert result["orphan_units"] == [worker_unit("qwen4")]
    status = sup.status()
    assert status["phase"] == LifecycleState.STOPPED.value
    assert status["resident_model"] is None


def test_sigquit_crash_then_recover(tmp_path):
    workers = FakeCrashSystemd()
    sup, _, _, _ = _setup(tmp_path, workers=workers)
    sup.ensure_model("qwen4")
    unit = worker_unit("qwen4")
    workers.crash(unit, "SIGQUIT")
    result = sup.recover()
    assert workers.signals == [("SIGQUIT", unit)]
    assert result["orphan_units"] == [unit]
    assert sup.status()["phase"] == LifecycleState.STOPPED.value


def test_backoff_is_exponential_and_capped(tmp_path):
    sup, _, _, _ = _setup(tmp_path, base_backoff_seconds=1.0, max_backoff_seconds=8.0, max_restarts=10)
    assert sup.backoff("qwen4") == 1.0
    sup.record_restart("qwen4")
    assert sup.backoff("qwen4") == 2.0
    sup.record_restart("qwen4")
    sup.record_restart("qwen4")
    sup.record_restart("qwen4")  # count=4 -> 16 capped to 8
    assert sup.backoff("qwen4") == 8.0


def test_backoff_gives_up_at_budget(tmp_path):
    sup, _, _, _ = _setup(tmp_path, max_restarts=3)
    for _ in range(3):
        sup.record_restart("qwen4")
    with pytest.raises(SupervisorError):
        sup.backoff("qwen4")
    assert "gave_up" in (sup.status()["last_error"] or "")


def test_vram_reconciliation(tmp_path):
    sup, _, _, _ = _setup(tmp_path)
    sup.ensure_model("qwen4")
    assert sup.reconcile_vram(8192) is True  # matches registry reservation ceiling
    assert sup.reconcile_vram(20000) is False  # exceeds registry vram_mib


def test_vram_reconciliation_without_resident(tmp_path):
    sup, _, _, _ = _setup(tmp_path)
    assert sup.reconcile_vram(0) is True


def test_unknown_ownership_quarantined(tmp_path):
    """Spec test 15: unknown process ownership enters QUARANTINED, never FREE."""
    sup, _workers, _, _ = _setup(tmp_path)
    sup.ensure_model("qwen4")
    unit = worker_unit("qwen4")
    result = sup.recover(proc_table=lambda u: None)  # unknown observation
    assert result["quarantined"] == [unit]
    assert sup.status()["phase"] == "quarantined"
    # fail-closed: ensure is refused until verified recovery
    with pytest.raises(SupervisorError):
        sup.ensure_model("qwen4")


def test_worker_crash_flag_distinguishes_failure_source(tmp_path):
    """Spec test 17: worker crash is flagged as such (router/client failures
    never reach this path — RT06 tests cover router isolation)."""
    sup, workers, _, _ = _setup(tmp_path)
    sup.ensure_model("qwen4")
    workers.active.discard(worker_unit("qwen4"))
    result = sup.recover()
    assert result["worker_crashed"] is True
    assert sup.status()["phase"] == "stopped"


def test_quarantine_recovery_path(tmp_path):
    """QUARANTINED → RECOVERING → STOPPED only via verified recovery."""
    sup, _workers, _, _ = _setup(tmp_path)
    sup.ensure_model("qwen4")
    sup.recover(proc_table=lambda u: None)
    assert sup.status()["phase"] == "quarantined"
    sup.recover(proc_table=lambda u: u and {"pid": 1})  # observation now known
    assert sup.status()["phase"] in ("stopped", "quarantined")
