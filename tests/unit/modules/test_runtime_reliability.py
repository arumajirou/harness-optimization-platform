"""Runtime reliability platform — CPU-only tests (mission feat/runtime-reliability-20270101).

Covers §7 required test list minus GPU-gated cases: identity (192K vs 512K adapter),
lease contention/staleness/PID-reuse, active-request protection, state machine legality,
retry/circuit-breaker/loop detection, boot recovery, config drift, security (traversal,
log injection), signal attribution.
"""
import json
import multiprocessing
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from threading import Barrier

import pytest

from optimizer_platform.modules.runtime_reliability.boot import (
    REQUIRED_BOOT_ORDER,
    BootRecoveryCoordinator,
)
from optimizer_platform.modules.runtime_reliability.identity import (
    IdentityMismatch,
    ModelIdentity,
    assert_identity_match,
)
from optimizer_platform.modules.runtime_reliability.lease import (
    GPULeaseAuthority,
    GPULeaseManager,
    LeaseCorruptError,
    LeaseError,
    LeaseHeldError,
    PidReusedError,
)
from optimizer_platform.modules.runtime_reliability.loopguard import (
    BudgetExhaustedError,
    CircuitBreaker,
    LoopDetector,
    RetryBudget,
)
from optimizer_platform.modules.runtime_reliability.protection import (
    ActiveRequestRegistry,
    DrainTimeoutAnomaly,
    UnloadBlockedError,
    unload_guard,
)
from optimizer_platform.modules.runtime_reliability.reconciliation import (
    detect_drift,
    propose_fix,
)
from optimizer_platform.modules.runtime_reliability.signals import attribute_signals
from optimizer_platform.modules.runtime_reliability.state import (
    IllegalTransition,
    RecoveryStateMachine,
)


def make_identity(**overrides):
    base = {
        "model_id": "swift-qwen4-35b-a3b-nvfp4-basalt-192k",
        "model_sha256": "a" * 64,
        "adapter_sha256": None,
        "adapter_composition": (),
        "quantization": "nvfp4",
        "engine_version": "basalt-0.12.0",
        "context_window": 196608,
        "kv_cache_format": "int8",
        "gpu_offload": "full",
        "endpoint": "http://127.0.0.1:19214",
        "runtime_config_sha256": "b" * 64,
    }
    base.update(overrides)
    return ModelIdentity(**base)


# --- identity ---------------------------------------------------------

def test_identity_192k_vs_512k_adapter_are_distinct():
    a = make_identity()
    b = make_identity(
        model_id="swift-qwen4-35b-a3b-nvfp4-basalt-512k",
        adapter_sha256="c" * 64,
        adapter_composition=("ext-06",),
        context_window=524288,
    )
    assert a.identity_key() != b.identity_key()
    with pytest.raises(IdentityMismatch):
        assert_identity_match(a, b)


def test_identity_same_config_matches():
    assert make_identity().identity_key() == make_identity().identity_key()
    assert_identity_match(make_identity(), make_identity())


def test_identity_adapter_sha_mismatch_detected():
    with pytest.raises(IdentityMismatch) as exc:
        assert_identity_match(
            make_identity(), make_identity(adapter_sha256="d" * 64)
        )
    assert "adapter_sha256" in str(exc.value)


def test_identity_context_mismatch_detected():
    with pytest.raises(IdentityMismatch) as exc:
        assert_identity_match(make_identity(), make_identity(context_window=524288))
    assert "context_window" in str(exc.value)


def test_identity_name_only_similarity_is_not_identity():
    # same display prefix but different engine version -> distinct identity
    with pytest.raises(IdentityMismatch):
        assert_identity_match(
            make_identity(), make_identity(engine_version="basalt-0.11.0")
        )


# --- lease ------------------------------------------------------------

class FakeProc:
    def __init__(self, boot="boot-1", start="1000"):
        self.boot, self.start = boot, start


def _multiprocess_lease_contender(path, barrier, results):
    authority = GPULeaseAuthority(path, proc=FakeProc())
    try:
        barrier.wait(timeout=5)
        record = authority.acquire("multiprocess-test", timeout_s=0.2, poll_s=0.01)
    except LeaseHeldError:
        results.put("held")
    else:
        results.put("acquired")
        time.sleep(0.4)
        authority.release(record)


def test_lease_acquisition_is_mutually_exclusive_across_processes(tmp_path):
    context = multiprocessing.get_context("spawn")
    path = tmp_path / "gpu.multiprocess"
    barrier = context.Barrier(2)
    results = context.Queue()
    workers = [
        context.Process(target=_multiprocess_lease_contender, args=(path, barrier, results))
        for _ in range(2)
    ]
    for worker in workers:
        worker.start()
    observed = [results.get(timeout=5) for _ in workers]
    for worker in workers:
        worker.join(timeout=5)
        assert not worker.is_alive()
        assert worker.exitcode == 0
    assert sorted(observed) == ["acquired", "held"]
    results.close()
    results.join_thread()


def test_lease_mutual_exclusion(tmp_path):
    p = tmp_path / "gpu.lease"
    m1, m2 = GPULeaseManager(p, proc=FakeProc()), GPULeaseManager(p, proc=FakeProc())
    l1 = m1.acquire("opencode-router")
    with pytest.raises(LeaseHeldError):
        m2.acquire("hermes-router")
    m1.release(l1)
    l2 = m2.acquire("hermes-router")
    assert l2.owner == "hermes-router"


def test_lease_reacquire_by_same_owner_renews(tmp_path):
    p = tmp_path / "gpu.lease"
    clock = [1.0]
    m = GPULeaseManager(p, proc=FakeProc(), ttl_s=10, clock=lambda: clock[0])
    first = m.acquire("router")
    clock[0] = 5.0
    l2 = m.acquire("router")
    assert l2.owner == "router"
    assert l2.expires_at > first.expires_at


def test_lease_same_owner_label_does_not_transfer_process_ownership(tmp_path):
    p = tmp_path / "gpu.lease"
    first = GPULeaseManager(p, proc=FakeProc(start="1000"))
    second = GPULeaseManager(p, proc=FakeProc(start="2000"))
    lease = first.acquire("shared-label")
    with pytest.raises(LeaseHeldError):
        second.acquire("shared-label")
    first.release(lease)


def test_lease_stale_heartbeat_cannot_replace_current_owner(tmp_path):
    p = tmp_path / "gpu.lease"
    first = GPULeaseManager(p, proc=FakeProc())
    second = GPULeaseManager(p, proc=FakeProc(start="2000"))
    old = first.acquire("a")
    first.release(old)
    current = second.acquire("b")
    with pytest.raises(LeaseError):
        first.heartbeat(old)
    assert json.loads(p.read_text())["owner"] == current.owner
    second.release(current)


def test_lease_stale_release_cannot_remove_replacement(tmp_path):
    p = tmp_path / "gpu.lease"
    first = GPULeaseManager(p, proc=FakeProc())
    second = GPULeaseManager(p, proc=FakeProc(start="2000"))
    old = first.acquire("a")
    first.release(old)
    current = second.acquire("b")
    first.release(old)
    assert json.loads(p.read_text())["owner"] == current.owner
    second.release(current)


def test_lease_manager_rejects_symlinked_lease_path(tmp_path):
    target = tmp_path / "outside.json"
    target.write_text("preserve")
    path = tmp_path / "gpu.lease"
    path.symlink_to(target)
    manager = GPULeaseManager(path, proc=FakeProc())
    with pytest.raises(LeaseError):
        manager.acquire("router")
    assert target.read_text() == "preserve"


def test_lease_manager_concurrent_acquire_has_one_winner(tmp_path):
    path = tmp_path / "gpu.lease"
    managers = [GPULeaseManager(path, proc=FakeProc(start=str(i))) for i in (1, 2)]
    barrier = Barrier(2)
    def acquire(manager):
        barrier.wait()
        try:
            return manager.acquire("router")
        except LeaseHeldError:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(acquire, managers))
    assert sum(record is not None for record in results) == 1


def test_manager_and_authority_share_one_exclusive_lease(tmp_path):
    path = tmp_path / "gpu.shared"
    manager = GPULeaseManager(path, proc=FakeProc())
    record = manager.acquire("manager")
    authority = GPULeaseAuthority(path, proc=FakeProc())
    with pytest.raises(LeaseHeldError):
        authority.acquire("authority", timeout_s=0.0)
    manager.release(record)


def test_lease_stale_reclaim_only_when_holder_gone(tmp_path):
    p = tmp_path / "gpu.lease"
    clock = [0.0]
    p.write_text(json.dumps({
        "owner": "router", "pid": 99999, "start_time": "1000",
        "boot_id": "boot-1", "expires_at": 10.0, "generation": 1,
        "holder_token": "old-token",
    }))
    clock[0] = 20.0  # lease expired
    # recorded identity (pytest pid, start 1000, boot-1) does not resolve to a
    # live process on this boot -> default probe says gone -> reclaim allowed
    m2 = GPULeaseManager(p, proc=FakeProc(), ttl_s=10, clock=lambda: clock[0])
    l2 = m2.acquire("router-2")
    assert l2.owner == "router-2"


def test_lease_expired_holder_alive_blocks_takeover(tmp_path):
    # cross-process case (judge Major-1): recorded holder is a DIFFERENT pid
    # that the probe confirms alive -> a different owner must not steal it.
    p = tmp_path / "gpu.lease"
    clock = [0.0]
    p.write_text(json.dumps({
        "owner": "holder", "pid": 99999, "start_time": "55555",
        "boot_id": "boot-1", "expires_at": 10.0, "generation": 1,
        "holder_token": "old-token",
    }))
    clock[0] = 20.0
    m2 = GPULeaseManager(
        p, proc=FakeProc(boot="boot-1"), ttl_s=10, clock=lambda: clock[0],
        holder_probe=lambda r: True,
    )
    with pytest.raises(PidReusedError):
        m2.acquire("thief")


def test_lease_expired_holder_gone_allows_reclaim(tmp_path):
    p = tmp_path / "gpu.lease"
    clock = [0.0]
    p.write_text(json.dumps({
        "owner": "holder", "pid": 99999, "start_time": "55555",
        "boot_id": "boot-1", "expires_at": 10.0, "generation": 1,
        "holder_token": "old-token",
    }))
    clock[0] = 20.0
    m2 = GPULeaseManager(
        p, proc=FakeProc(boot="boot-1"), ttl_s=10, clock=lambda: clock[0],
        holder_probe=lambda r: False,
    )
    l2 = m2.acquire("new-owner")
    assert l2.owner == "new-owner"


def test_lease_heartbeat_rejects_record_with_forged_holder_token(tmp_path):
    from dataclasses import replace

    authority = GPULeaseAuthority(tmp_path / "gpu.auth", proc=FakeProc())
    record = authority.acquire("owner", timeout_s=0.0)
    forged = replace(record, holder_token="forged-holder-token")
    with pytest.raises(LeaseError):
        authority.heartbeat(forged)
    assert authority.validate(record)
    authority.release(record)


def test_lease_corrupt_lock_fails_closed(tmp_path):
    p = tmp_path / "gpu.lease"
    p.write_text("{{{not json")
    m = GPULeaseManager(p, proc=FakeProc())
    with pytest.raises(LeaseCorruptError):
        m.acquire("x")


@pytest.mark.parametrize("manager_type", [GPULeaseManager, GPULeaseAuthority])
def test_lease_wrong_field_types_fail_as_corrupt_error(tmp_path, manager_type):
    path = tmp_path / "lease.json"
    path.write_text(json.dumps({
        "owner": "owner", "pid": os.getpid(), "start_time": "1",
        "boot_id": "boot-1", "expires_at": "not-a-number",
        "generation": 1, "holder_token": "token",
    }))
    manager = manager_type(path, proc=FakeProc())
    with pytest.raises(LeaseCorruptError):
        manager.acquire("next")


def test_holder_probe_fails_closed_when_boot_identity_is_unknown(monkeypatch):
    import optimizer_platform.modules.runtime_reliability.lease as lease_module
    monkeypatch.setattr(lease_module, "_current_boot_id", lambda: "")
    record = lease_module.LeaseRecord("owner", 123, "1", "boot-1", 10.0)
    assert lease_module._default_holder_probe(record) is True


def test_holder_probe_fails_closed_when_record_boot_identity_is_blank(monkeypatch):
    import optimizer_platform.modules.runtime_reliability.lease as lease_module
    monkeypatch.setattr(lease_module, "_current_boot_id", lambda: "boot-1")
    record = lease_module.LeaseRecord("owner", 123, "1", "", 10.0)
    assert lease_module._default_holder_probe(record) is True


def test_holder_probe_fails_closed_on_proc_permission_error(monkeypatch):
    import optimizer_platform.modules.runtime_reliability.lease as lease_module
    monkeypatch.setattr(lease_module, "_current_boot_id", lambda: "boot-1")
    original = lease_module.Path.read_text
    def denied(path, *args, **kwargs):
        if str(path) == "/proc/123/stat":
            raise PermissionError("denied")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(lease_module.Path, "read_text", denied)
    record = lease_module.LeaseRecord("owner", 123, "1", "boot-1", 10.0)
    assert lease_module._default_holder_probe(record) is True


def test_authority_rejects_symlinked_lease_path(tmp_path):
    target = tmp_path / "outside.json"
    target.write_text("preserve")
    path = tmp_path / "gpu.auth"
    path.symlink_to(target)
    authority = GPULeaseAuthority(path, proc=FakeProc())
    with pytest.raises(LeaseError):
        authority.acquire("router", timeout_s=0.0)
    assert target.read_text() == "preserve"


# --- active request protection ---------------------------------------

def test_unload_blocked_while_request_in_flight():
    reg = ActiveRequestRegistry()
    reg.enter("r1")
    with pytest.raises(UnloadBlockedError):
        unload_guard(reg)


def test_unload_blocked_while_streaming():
    reg = ActiveRequestRegistry()
    reg.enter("r1", streaming=True)
    with pytest.raises(UnloadBlockedError):
        unload_guard(reg)


def test_unload_allowed_when_idle():
    reg = ActiveRequestRegistry()
    reg.enter("r1")
    reg.complete("r1")
    unload_guard(reg)


def test_duplicate_request_ids_keep_both_attempts_active():
    reg = ActiveRequestRegistry()
    first = reg.enter("same")
    second = reg.enter("same")
    reg.complete("same", first)
    assert reg.active() == ("same",)
    assert reg.count("same") == 1
    reg.complete("same", second)
    assert reg.active() == ()


def test_drain_timeout_records_anomaly_without_kill():
    reg = ActiveRequestRegistry()
    reg.enter("r1", streaming=True)
    anomalies = []
    result = reg.drain(timeout_s=0.01, anomaly_sink=anomalies.append)
    assert result is False
    assert len(anomalies) == 1
    assert isinstance(anomalies[0], DrainTimeoutAnomaly)
    assert reg.count("r1") == 1  # request NOT killed


# --- state machine ----------------------------------------------------

def test_state_machine_legal_path():
    sm = RecoveryStateMachine()
    for s in ("READY", "BUSY", "DRAINING", "UNLOADING", "UNLOADED"):
        sm.transition(s)
    assert sm.state == "UNLOADED"


def test_state_machine_forbidden_transitions():
    for path in (
        ["BUSY"],  # STARTING->BUSY forbidden
        ["READY", "UNLOADING"],  # READY->UNLOADING forbidden
        ["READY", "BUSY", "READY", "LOADING"],  # READY->LOADING forbidden
    ):
        sm = RecoveryStateMachine()
        with pytest.raises(IllegalTransition):
            for s in path:
                sm.transition(s)


def test_state_machine_blocked_is_operator_gated():
    sm = RecoveryStateMachine()
    sm.transition("READY")
    sm.transition("FAILED")
    with pytest.raises(IllegalTransition):
        sm.transition("READY")  # FAILED->READY forbidden; requires operator -> RECOVERING
    sm.transition("RECOVERING")


def test_blocked_recovery_requires_consumable_operator_approval():
    from optimizer_platform.modules.runtime_reliability.state import (
        RecoveryApprovalAuthority,
    )
    authority = RecoveryApprovalAuthority(lambda actor, _reason: actor == "operator-1")
    sm = RecoveryStateMachine(approval_authority=authority)
    sm.transition("BLOCKED")
    with pytest.raises(IllegalTransition):
        sm.transition("RECOVERING")
    token = authority.issue("operator-1", "resume after inspection")
    sm.transition("RECOVERING", approval_token=token)
    sm.transition("BLOCKED")
    with pytest.raises(IllegalTransition):
        sm.transition("RECOVERING", approval_token=token)


def test_recovery_approval_expires():
    from optimizer_platform.modules.runtime_reliability.state import (
        RecoveryApprovalAuthority,
    )

    clock = [0.0]
    authority = RecoveryApprovalAuthority(
        lambda _actor, _reason: True, clock=lambda: clock[0], ttl_s=5.0
    )
    token = authority.issue("operator", "reviewed")
    clock[0] = 6.0
    assert authority.consume(token, "BLOCKED", "RECOVERING") is False


def test_recovery_approval_rejects_unauthenticated_operator():
    from optimizer_platform.modules.runtime_reliability.state import (
        RecoveryApprovalAuthority,
    )

    authority = RecoveryApprovalAuthority(lambda _actor, _reason: False)
    with pytest.raises(PermissionError):
        authority.issue("untrusted-operator", "resume")


def test_recovery_approval_is_single_use_under_concurrent_consumption():
    from optimizer_platform.modules.runtime_reliability.state import (
        RecoveryApprovalAuthority,
    )

    authority = RecoveryApprovalAuthority(lambda _actor, _reason: True)
    token = authority.issue("operator", "reviewed")
    with ThreadPoolExecutor(max_workers=2) as pool:
        accepted = list(pool.map(
            lambda _: authority.consume(token, "BLOCKED", "RECOVERING"), range(2)
        ))
    assert accepted.count(True) == 1
    assert accepted.count(False) == 1


# --- loop guard -------------------------------------------------------

def test_circuit_breaker_opens_after_threshold_and_resets():
    clock = [0.0]
    cb = CircuitBreaker(fail_threshold=3, reset_s=60, clock=lambda: clock[0])
    cb.record_failure()
    cb.record_failure()
    assert not cb.is_open()
    cb.record_failure()
    assert cb.is_open()
    clock[0] = 61.0
    assert not cb.is_open()  # cooldown elapsed -> half-open


def test_retry_budget_exhaustion():
    rb = RetryBudget(max_attempts=2)
    rb.attempt()
    rb.attempt()
    with pytest.raises(BudgetExhaustedError):
        rb.attempt()


def test_load_unload_loop_detection_stops_recovery():
    clock = [0.0]
    det = LoopDetector(window_s=60, max_ops=4, clock=lambda: clock[0])
    for i in range(4):
        det.record("load:192k")
        det.record("unload:192k")
        clock[0] = float(i)
    # 4 loads + 4 unloads within window exceeds max_ops=4 total -> detected
    with pytest.raises(RuntimeError):
        det.record("load:192k")


def test_idempotency_key_dedupes():
    from optimizer_platform.modules.runtime_reliability.loopguard import idempotent

    calls = []

    @idempotent
    def recover(key):
        calls.append(key)
        return key

    assert recover("k1") == "k1"
    assert recover("k1") == "k1"
    assert calls == ["k1"]


def test_concurrent_idempotency_key_runs_operation_once():
    from optimizer_platform.modules.runtime_reliability.loopguard import idempotent
    calls = []
    barrier = Barrier(2)
    @idempotent
    def recover(key):
        calls.append(key)
        time.sleep(0.02)
        return key
    def invoke():
        barrier.wait()
        return recover("same")
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(lambda _i: invoke(), range(2))) == ["same", "same"]
    assert calls == ["same"]


def test_idempotency_bounds_in_flight_distinct_keys():
    from threading import Event

    from optimizer_platform.modules.runtime_reliability.loopguard import idempotent
    started, release = Event(), Event()
    @idempotent(max_entries=1)
    def recover(key):
        started.set()
        release.wait(timeout=1.0)
        return key
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(recover, "one")
        assert started.wait(timeout=1.0)
        with pytest.raises(RuntimeError):
            recover("two")
        release.set()
        assert first.result(timeout=1.0) == "one"


def test_loop_detector_bounds_distinct_operation_keys():
    clock = [0.0]
    detector = LoopDetector(window_s=1, max_ops=2, clock=lambda: clock[0], max_keys=2)
    detector.record("a")
    detector.record("b")
    clock[0] = 3.0
    detector.record("c")
    assert set(detector._events) == {"c"}


# --- boot recovery ----------------------------------------------------

def _boot_check_ok():
    return True


def _boot_check_false():
    return False


def _flaky_shared(attempts):
    with attempts.get_lock():
        attempts.value += 1
        current = attempts.value
    if current < 3:
        raise OSError("dependency not ready")
    return True


def _boot_steps(checks=None):
    checks = checks or {}
    return [(name, checks.get(name, _boot_check_ok)) for name in REQUIRED_BOOT_ORDER]


def test_boot_recovery_runs_steps_in_order():
    coord = BootRecoveryCoordinator(
        steps=_boot_steps(),
        max_retries=1,
    )
    result = coord.run()
    assert result.status == "READY"
    assert [step.name for step in result.results] == list(REQUIRED_BOOT_ORDER)


def test_boot_recovery_blocked_at_retry_limit():
    coord = BootRecoveryCoordinator(
        steps=_boot_steps({"gpu_lease_integrity": _boot_check_false}),
        max_retries=2,
    )
    result = coord.run()
    assert result.status == "BLOCKED"
    assert result.blocked_at == "gpu_lease_integrity"
    assert [s.name for s in result.results][-1] == "gpu_lease_integrity"
    assert result.results[-1].attempts == 3
    # never runs later steps after BLOCKED
    assert all(r.name != "basalt_health" for r in result.results)


def test_boot_check_exception_consumes_retry_budget():
    attempts = multiprocessing.get_context("spawn").Value("i", 0)
    result = BootRecoveryCoordinator(
        steps=_boot_steps({"boot_id": partial(_flaky_shared, attempts)}), max_retries=2
    ).run()
    assert result.status == "READY"
    assert result.results[0].attempts == 3
    assert attempts.value == 3


def _blocked_check():
    while True:
        time.sleep(60)


def _crashing_check():
    os._exit(23)


def _raising_check():
    raise RuntimeError("expected worker exception")


def test_boot_worker_normal_completion_and_exception():
    completed = BootRecoveryCoordinator(_boot_steps(), timeout_s=1).run()
    assert completed.status == "READY"
    assert all(step.failure is None for step in completed.results)
    failed = BootRecoveryCoordinator(
        _boot_steps({"boot_id": _raising_check}), max_retries=1, timeout_s=1
    ).run()
    assert failed.status == "BLOCKED"
    assert failed.results[0].attempts == 2
    assert failed.results[0].failure == "checks-failed"


def test_boot_worker_times_out_permanently_blocked_callback_and_cleans_child():
    before = {child.pid for child in multiprocessing.active_children()}
    started = time.monotonic()
    result = BootRecoveryCoordinator(
        _boot_steps({"boot_id": _blocked_check}), timeout_s=0.15, cleanup_timeout_s=0.1
    ).run()
    elapsed = time.monotonic() - started
    assert result.status == "BLOCKED"
    assert result.results[0].failure == "timeout"
    assert elapsed < 1.0
    assert {child.pid for child in multiprocessing.active_children()} <= before


def test_boot_worker_reports_failed_reap_after_kill(monkeypatch):
    from optimizer_platform.modules.runtime_reliability.boot import (
        BootRecoveryCoordinator,
    )

    class UnreapableWorker:
        pid = 12345

        def is_alive(self):
            return True

        def join(self, _timeout):
            return None

        def terminate(self):
            return None

        def kill(self):
            return None

    monkeypatch.setattr("optimizer_platform.modules.runtime_reliability.boot.os.killpg", lambda *_args: None)
    coordinator = BootRecoveryCoordinator(_boot_steps(), cleanup_timeout_s=0.01)
    assert coordinator._stop_worker(UnreapableWorker()) is False


def test_boot_worker_surfaces_failed_cleanup_with_timeout_reason(monkeypatch):
    from optimizer_platform.modules.runtime_reliability.boot import (
        BootRecoveryCoordinator,
    )

    stop_worker = BootRecoveryCoordinator._stop_worker

    def stop_then_report_unreaped(coordinator, process):
        stop_worker(coordinator, process)
        return False

    monkeypatch.setattr(BootRecoveryCoordinator, "_stop_worker", stop_then_report_unreaped)
    result = BootRecoveryCoordinator(
        _boot_steps({"boot_id": _blocked_check}), timeout_s=0.1, cleanup_timeout_s=0.1
    ).run()
    assert result.status == "BLOCKED"
    assert result.results[0].failure == "worker-cleanup-failed: timeout"


def test_boot_worker_cancellation_and_crash_are_reported():
    cancellation = threading.Event()
    result_box = []
    coordinator = BootRecoveryCoordinator(
        _boot_steps({"boot_id": _blocked_check}),
        timeout_s=2,
        cleanup_timeout_s=0.1,
        cancel_event=cancellation,
    )
    runner = threading.Thread(target=lambda: result_box.append(coordinator.run()))
    runner.start()
    time.sleep(0.1)
    cancellation.set()
    runner.join(timeout=1)
    assert not runner.is_alive()
    assert result_box[0].results[0].failure == "cancelled"

    crashed = BootRecoveryCoordinator(
        _boot_steps({"boot_id": _crashing_check}), timeout_s=1
    ).run()
    assert crashed.status == "BLOCKED"
    assert crashed.results[0].failure.startswith("worker-crashed:")


def test_boot_worker_repeated_timeout_does_not_prevent_later_recovery():
    timeout_coordinator = BootRecoveryCoordinator(
        _boot_steps({"boot_id": _blocked_check}), timeout_s=0.1, cleanup_timeout_s=0.1
    )
    assert timeout_coordinator.run().results[0].failure == "timeout"
    assert timeout_coordinator.run().results[0].failure == "timeout"
    recovered = BootRecoveryCoordinator(_boot_steps(), timeout_s=1).run()
    assert recovered.status == "READY"


def test_boot_coordinator_rejects_incomplete_or_misordered_checks():
    with pytest.raises(ValueError):
        BootRecoveryCoordinator(
            steps=_boot_steps(),
            required_order=["lease", "router"],
        )
    with pytest.raises(ValueError):
        BootRecoveryCoordinator(steps=[], required_order=[])
    with pytest.raises(ValueError):
        BootRecoveryCoordinator(steps=[("boot_id", lambda: True)])


def test_boot_coordinator_rejects_caller_defined_shortcut_order():
    with pytest.raises(ValueError):
        BootRecoveryCoordinator(
            steps=[("boot_id", lambda: True)], required_order=["boot_id"]
        )


# --- reconciliation + security ---------------------------------------

def test_detect_drift_context_and_identity():
    findings = detect_drift(
        hermes_model="swift-qwen4-35b-a3b-nvfp4-basalt-192k",
        hermes_context=524288,
        opencode_model="swift-selected-harness-512k",
        router_models=[
            {"id": "swift-qwen4-35b-a3b-nvfp4-basalt-192k", "context_length": 196608},
            {"id": "swift-selected-harness-512k", "context_length": 524288},
        ],
        loaded_identity=make_identity(),
    )
    kinds = {f.kind for f in findings}
    assert "context_mismatch" in kinds
    assert "client_model_mismatch" in kinds


def test_detect_drift_clean():
    identity = make_identity()
    findings = detect_drift(
        hermes_model=identity.model_id,
        hermes_context=identity.context_window,
        opencode_model=identity.model_id,
        router_models=[
            {"id": identity.model_id, "context_length": 196608},
        ],
        loaded_identity=identity,
        client_identities={"hermes": identity, "opencode": identity},
        router_identities=[identity],
    )
    assert findings == []


def test_detect_drift_reports_client_and_router_endpoint_mismatch():
    findings = detect_drift(
        hermes_model=make_identity().model_id,
        hermes_context=make_identity().context_window,
        opencode_model=make_identity().model_id,
        router_models=[{"id": make_identity().model_id}],
        loaded_identity=make_identity(),
        expected_router_endpoint="http://127.0.0.1:18081",
        hermes_endpoint="http://127.0.0.1:19091",
        opencode_endpoint="http://127.0.0.1:18081",
        client_identities={"hermes": make_identity(), "opencode": make_identity()},
        router_identities=[make_identity()],
    )
    assert any(f.kind == "endpoint_mismatch" for f in findings)


def test_detect_drift_compares_full_router_identity():
    loaded = make_identity()
    findings = detect_drift(
        hermes_model=loaded.model_id,
        hermes_context=loaded.context_window,
        opencode_model=loaded.model_id,
        router_models=[{"id": loaded.model_id}],
        loaded_identity=loaded,
        client_identities={"hermes": loaded, "opencode": loaded},
        router_identities=[make_identity(context_window=524288)],
    )
    assert any("context_window" in f.detail for f in findings)


def test_detect_drift_requires_and_compares_full_client_and_router_identity():
    loaded = make_identity()
    changed_client = make_identity(adapter_sha256="c" * 64, adapter_composition=("adapter-c",))
    changed_router = make_identity(engine_version="basalt-0.13.0")
    findings = detect_drift(
        hermes_model=loaded.model_id,
        hermes_context=loaded.context_window,
        opencode_model=loaded.model_id,
        router_models=[{"id": loaded.model_id}],
        loaded_identity=loaded,
        client_identities={"hermes": changed_client, "opencode": loaded},
        router_identities=[changed_router],
    )
    assert any(f.kind == "client_identity_mismatch" and "adapter_sha256" in f.detail for f in findings)
    assert any(f.kind == "router_identity_mismatch" and "engine_version" in f.detail for f in findings)


def test_detect_drift_surfaces_missing_full_identity_evidence():
    loaded = make_identity()
    findings = detect_drift(
        hermes_model=loaded.model_id,
        hermes_context=loaded.context_window,
        opencode_model=loaded.model_id,
        router_models=[{"id": loaded.model_id}],
        loaded_identity=loaded,
        expected_router_endpoint=loaded.endpoint,
    )
    kinds = {finding.kind for finding in findings}
    assert "client_identity_unavailable" in kinds
    assert "router_identity_unavailable" in kinds
    assert "endpoint_unavailable" in kinds


def test_propose_fix_writes_backup_and_candidate_with_hashes(tmp_path):
    original = tmp_path / "client.json"
    original.write_text(json.dumps({"model": "old"}))
    proposal = propose_fix(
        original_config=original,
        candidate={"model": "new"},
        backup_dir=tmp_path / "backups",
    )
    assert proposal.backup_sha256 == _sha(original.read_text())
    assert proposal.candidate_path.exists()
    assert original.read_text() == json.dumps({"model": "old"})  # original untouched


def test_repeated_fix_proposals_keep_earlier_artifacts_immutable(tmp_path):
    original = tmp_path / "client.json"
    original.write_text('{"model":"old"}')
    backup_dir = tmp_path / "backups"
    first = propose_fix(original, {"model": "new-1"}, backup_dir)
    first_backup = first.backup_path.read_text()
    original.write_text('{"model":"changed"}')
    second = propose_fix(original, {"model": "new-2"}, backup_dir)
    assert first.backup_path != second.backup_path
    assert first.candidate_path != second.candidate_path
    assert first.backup_path.read_text() == first_backup
    assert first.backup_sha256 == _sha(first_backup)


def test_propose_fix_does_not_follow_predictable_output_symlinks(tmp_path):
    original = tmp_path / "client.json"
    original.write_text("{}")
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    target = tmp_path / "outside.txt"
    target.write_text("preserve")
    (backup_dir / "client.json.bak-reliability").symlink_to(target)
    propose_fix(original, {"model": "candidate"}, backup_dir)
    assert target.read_text() == "preserve"


def test_propose_fix_rejects_traversal(tmp_path):
    original = tmp_path / "client.json"
    original.write_text("{}")
    with pytest.raises(ValueError):
        propose_fix(
            original_config=original,
            candidate={"model": "x"},
            backup_dir=tmp_path / "..",
        )


def test_log_injection_sanitized():
    from optimizer_platform.modules.runtime_reliability.reconciliation import (
        DriftFinding,
    )

    f = DriftFinding(kind="x", detail="model\nfake journal line 20:00:48 stopped")
    assert "\n" not in f.safe_detail()
    assert "\\n" in f.safe_detail()


def _sha(text):
    import hashlib

    return hashlib.sha256(text.encode()).hexdigest()


# --- signal attribution -----------------------------------------------

def test_signal_attribution_parses_systemd_line():
    line = (
        "12月 31 20:00:48 host systemd[5048]: opencode-llama-swap.service: "
        "Sent signal SIGQUIT to main process 3503947 (llama-swap) on client request."
    )
    recs = attribute_signals([line])
    assert len(recs) == 1
    r = recs[0]
    assert r.signal == "SIGQUIT"
    assert r.pid == 3503947
    assert r.unit == "opencode-llama-swap.service"
    assert r.attribution == "client-request"
    assert r.requester is None  # not recorded by journal -> UNKNOWN, never guessed
    assert r.limitation
    assert r.timestamp == "12月 31 20:00:48"


def test_signal_attribution_ignores_non_matching_lines():
    assert attribute_signals(["random log line", "Sent nothing here"]) == []


def test_signal_like_parse_failures_are_reported():
    unmatched = []
    assert attribute_signals(
        ["host systemd[1]: unit: Sent signal SIGTERM to process format-changed"],
        unparsed_sink=unmatched.append,
    ) == []
    assert len(unmatched) == 1


def test_signal_like_parse_failure_is_not_silently_dropped():
    from optimizer_platform.modules.runtime_reliability.signals import SignalParseError
    with pytest.raises(SignalParseError):
        attribute_signals(["host systemd[1]: unit: Sent signal SIGTERM format changed"])


# --- gap slice 2027-01-01: boot-id invalidation (mission §3-C) ---------

def test_lease_from_previous_boot_is_reclaimed(tmp_path):
    # After a reboot, processes of the previous boot cannot exist; a lease
    # record from an older boot must be reclaimable even while unexpired
    # and even when the new owner differs.
    p = tmp_path / "gpu.lease"
    p.write_text(json.dumps({
        "owner": "router-old", "pid": 99999, "start_time": "1000",
        "boot_id": "boot-old", "expires_at": 999999.0, "generation": 1,
        "holder_token": "old-token",
    }))
    m2 = GPULeaseManager(p, proc=FakeProc(boot="boot-new"), ttl_s=600)
    l2 = m2.acquire("router-new")  # must NOT raise LeaseHeldError
    assert l2.owner == "router-new"
    assert l2.boot_id == "boot-new"


def test_lease_same_owner_different_boot_not_blindly_renewed(tmp_path):
    p = tmp_path / "gpu.lease"
    p.write_text(json.dumps({
        "owner": "router", "pid": 99999, "start_time": "1000",
        "boot_id": "boot-old", "expires_at": 999999.0, "generation": 1,
        "holder_token": "old-token",
    }))
    m2 = GPULeaseManager(p, proc=FakeProc(boot="boot-new"), ttl_s=600)
    l2 = m2.acquire("router")
    assert l2.boot_id == "boot-new"


# --- gap slice: health false positive (mission §7) ----------------------

def test_health_200_during_loading_is_not_ready():
    from optimizer_platform.modules.runtime_reliability.readiness import (
        ReadinessError,
        require_ready,
        verify_ready,
    )

    assert verify_ready(health_ok=True, load_confirmed=False) is False
    assert verify_ready(health_ok=False, load_confirmed=True) is False
    assert verify_ready(health_ok=True, load_confirmed=True) is True
    with pytest.raises(ReadinessError):
        require_ready(health_ok=True, load_confirmed=False)
    require_ready(health_ok=True, load_confirmed=True)


# --- gap slice: recovery state persistence / crash / rollback (§7) ------

def test_recovery_state_persists_across_crash(tmp_path):
    from optimizer_platform.modules.runtime_reliability.persistence import (
        PersistentRecoveryStateMachine,
    )

    path = tmp_path / "recovery-state.json"
    sm = PersistentRecoveryStateMachine(path)
    sm.transition("READY")
    sm.transition("BUSY")
    # crash: a fresh instance must resume from the persisted state
    sm2 = PersistentRecoveryStateMachine.load(path)
    assert sm2.state == "BUSY"
    sm2.transition("DRAINING")
    with pytest.raises(IllegalTransition):
        sm2.transition("LOADING")  # DRAINING -> LOADING is forbidden


def test_failed_persistence_does_not_advance_live_state(tmp_path, monkeypatch):
    from optimizer_platform.modules.runtime_reliability.persistence import (
        PersistentRecoveryStateMachine,
    )
    sm = PersistentRecoveryStateMachine(tmp_path / "state.json")
    monkeypatch.setattr(sm, "_save", lambda *args: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        sm.transition("READY")
    assert sm.state == "STARTING"
    assert sm.history == []


def test_stale_persistence_instance_cannot_overwrite_transition(tmp_path):
    from optimizer_platform.modules.runtime_reliability.persistence import (
        PersistentRecoveryStateMachine,
        RecoveryStateConflictError,
    )
    path = tmp_path / "state.json"
    first = PersistentRecoveryStateMachine(path)
    first.transition("READY")
    stale = PersistentRecoveryStateMachine.load(path)
    first.transition("BUSY")
    with pytest.raises(RecoveryStateConflictError):
        stale.transition("DEGRADED")
    assert PersistentRecoveryStateMachine.load(path).state == "BUSY"


@pytest.mark.parametrize("payload", [
    {"state": 1, "history": []},
    {"state": "READY", "history": "BUSY"},
    {"state": "READY", "history": ["BUSY", 3]},
])
def test_persistence_rejects_malformed_state_and_history_types(tmp_path, payload):
    from optimizer_platform.modules.runtime_reliability.persistence import (
        PersistentRecoveryStateMachine,
        RecoveryStateCorruptError,
    )
    path = tmp_path / "state.json"
    path.write_text(json.dumps(payload))
    with pytest.raises(RecoveryStateCorruptError):
        PersistentRecoveryStateMachine.load(path)


def test_persistence_constructor_rejects_malformed_history(tmp_path):
    from optimizer_platform.modules.runtime_reliability.persistence import (
        PersistentRecoveryStateMachine,
        RecoveryStateCorruptError,
    )
    with pytest.raises(RecoveryStateCorruptError):
        PersistentRecoveryStateMachine(tmp_path / "state.json", history=["READY", 1])


def test_empty_evidence_manifest_is_not_intact(tmp_path):
    from optimizer_platform.modules.runtime_reliability.evidence import verify_manifest
    manifest = tmp_path / "SHA256SUMS"
    manifest.write_text("")
    assert any("empty" in issue for issue in verify_manifest(manifest))


def test_persistence_write_does_not_follow_symlinked_temp_file(tmp_path):
    from optimizer_platform.modules.runtime_reliability.persistence import (
        PersistentRecoveryStateMachine,
    )
    target = tmp_path / "outside.json"
    target.write_text("preserve")
    path = tmp_path / "state.json"
    path.with_suffix(".state.tmp").symlink_to(target)
    machine = PersistentRecoveryStateMachine(path)
    machine.transition("READY")
    assert target.read_text() == "preserve"


def test_recovery_state_corrupt_fails_closed(tmp_path):
    from optimizer_platform.modules.runtime_reliability.persistence import (
        PersistentRecoveryStateMachine,
        RecoveryStateCorruptError,
    )

    path = tmp_path / "recovery-state.json"
    path.write_text("not json")
    with pytest.raises(RecoveryStateCorruptError):
        PersistentRecoveryStateMachine.load(path)


def test_recovery_crash_mid_recovery_resumes_and_completes(tmp_path):
    from optimizer_platform.modules.runtime_reliability.persistence import (
        PersistentRecoveryStateMachine,
    )

    path = tmp_path / "recovery-state.json"
    sm = PersistentRecoveryStateMachine(path)
    sm.transition("READY")
    sm.transition("BUSY")
    sm.transition("RECOVERING")
    # crash mid-recovery, then resume on the legal path
    sm2 = PersistentRecoveryStateMachine.load(path)
    assert sm2.state == "RECOVERING"
    sm2.transition("VERIFYING")
    sm2.transition("READY")
    assert PersistentRecoveryStateMachine.load(path).state == "READY"


# --- gap slice: unload requires lease (C3 x C4 integration) -------------

def test_guarded_unload_holds_lease_authority_against_concurrent_release(tmp_path):
    from optimizer_platform.modules.runtime_reliability.protection import guarded_unload

    authority = GPULeaseAuthority(tmp_path / "gpu.auth", proc=FakeProc())
    record = authority.acquire("unloader", timeout_s=0.0)
    callback_entered = threading.Event()
    release_done = threading.Event()

    def unload():
        callback_entered.set()
        assert not release_done.wait(0.1)
        return "unloaded"

    def release():
        assert callback_entered.wait(2)
        authority.release(record)
        release_done.set()

    releaser = threading.Thread(target=release)
    releaser.start()
    result = guarded_unload(ActiveRequestRegistry(), authority, record, unload)
    assert result == "unloaded"
    releaser.join(2)
    assert release_done.is_set()
    assert not releaser.is_alive()


def test_guarded_unload_requires_lease(tmp_path):
    from optimizer_platform.modules.runtime_reliability.protection import (
        guarded_unload,
    )

    reg = ActiveRequestRegistry()
    authority = GPULeaseAuthority(tmp_path / "gpu.auth", proc=FakeProc())
    record = authority.acquire("unloader", timeout_s=0.0)
    with pytest.raises(UnloadBlockedError):
        guarded_unload(reg, True, record, lambda: None)  # a caller assertion is not proof
    guarded_unload(reg, authority, record, lambda: None)
    reg.enter("r1")
    with pytest.raises(UnloadBlockedError):
        guarded_unload(reg, authority, record, lambda: None)
    reg.complete("r1")
    authority.release(record)


# --- gap slice: evidence integrity (mission §7 audit integrity) ---------

def test_evidence_manifest_detects_tamper_and_missing(tmp_path):
    from optimizer_platform.modules.runtime_reliability.evidence import (
        verify_manifest,
        write_manifest,
    )

    a = tmp_path / "a.txt"
    b = tmp_path / "b.txt"
    a.write_text("x")
    b.write_text("y")
    manifest = tmp_path / "SHA256SUMS"
    write_manifest([a, b], manifest)
    assert verify_manifest(manifest) == []
    a.write_text("tampered")
    problems = verify_manifest(manifest)
    assert any("a.txt" in p for p in problems)
    assert not any("b.txt" in p for p in problems)
    b.unlink()
    problems = verify_manifest(manifest)
    assert any("b.txt" in p for p in problems)


# --- characterization: SIGTERM/SIGQUIT distinction (§7) -----------------

def test_signal_attribution_sigterm_and_sigquit_distinguished():
    lines = [
        ("12月 31 20:00:48 host systemd[5048]: opencode-llama-swap.service: "
         "Sent signal SIGQUIT to main process 3503947 (llama-swap) on client request."),
        ("1月 01 10:00:49 host systemd[1]: hermes-gateway.service: "
         "Sent signal SIGTERM to main process 42 (hermes) on client request."),
        "1月 01 10:00:49 host systemd[1]: Stopping opencode-llama-swap.service...",
    ]
    recs = attribute_signals(lines)
    assert len(recs) == 2
    assert {r.signal for r in recs} == {"SIGQUIT", "SIGTERM"}
    assert all(r.requester is None for r in recs)


# --- characterization: router/basalt down, API timeout (§7) -------------

def test_boot_recovery_blocked_at_router_down():
    steps = _boot_steps({"router_health": lambda: False})
    r = BootRecoveryCoordinator(steps, max_retries=1).run()
    assert r.status == "BLOCKED"
    assert r.blocked_at == "router_health"
    # sequence stops at the failing step; later steps are not executed
    assert [s.name for s in r.results] == list(REQUIRED_BOOT_ORDER[:5])


def test_api_timeout_recovery_path_within_retry_budget():
    sm = RecoveryStateMachine()
    sm.transition("READY")
    sm.transition("BUSY")
    sm.transition("RECOVERING")
    sm.transition("VERIFYING")
    sm.transition("FAILED")  # API timeout during verification
    sm.transition("RECOVERING")
    sm.transition("VERIFYING")
    sm.transition("READY")
    assert sm.state == "READY"
    # retry budget must bound this path
    budget = RetryBudget(max_attempts=2)
    budget.attempt()
    budget.attempt()
    with pytest.raises(BudgetExhaustedError):
        budget.attempt()


# --- judge round-1 findings (repair cycle 1) ----------------------------

def test_state_machine_exhaustive_forbidden_matrix():
    # meta-test: every state x target pair NOT in ALLOWED must raise;
    # every pair IN ALLOWED must succeed (judge Minor-5).
    from optimizer_platform.modules.runtime_reliability.state import ALLOWED

    states = set(ALLOWED)
    assert len(states) == 12
    for src in states:
        for dst in states:
            sm = RecoveryStateMachine()
            sm.state = src
            if dst in ALLOWED[src]:
                if src == "BLOCKED" and dst == "RECOVERING":
                    with pytest.raises(IllegalTransition):
                        sm.transition(dst)
                    continue
                sm.transition(dst)
                assert sm.state == dst
            else:
                with pytest.raises(IllegalTransition):
                    sm.transition(dst)
    # BLOCKED -> anything except RECOVERING is operator-gated
    for dst in states - {"RECOVERING"}:
        sm = RecoveryStateMachine()
        sm.state = "BLOCKED"
        with pytest.raises(IllegalTransition):
            sm.transition(dst)


def test_lease_heartbeat_rejects_non_owner(tmp_path):
    # judge Minor-8: heartbeat must re-validate the current record owner/pid
    from optimizer_platform.modules.runtime_reliability.lease import LeaseError

    p = tmp_path / "gpu.lease"
    clock = [0.0]
    m = GPULeaseManager(p, proc=FakeProc(), ttl_s=10, clock=lambda: clock[0])
    rec = m.acquire("router")
    clock[0] = 1.0
    l2 = m.heartbeat(rec)
    assert l2.expires_at > rec.expires_at
    # simulate another owner taking the lease, then stale heartbeat -> refuse
    d = json.loads(p.read_text())
    d["owner"] = "other"
    d["pid"] = 99999
    p.write_text(json.dumps(d))
    with pytest.raises(LeaseError):
        m.heartbeat(rec)


def test_persistence_unknown_state_rejected_and_history_capped(tmp_path):
    from optimizer_platform.modules.runtime_reliability.persistence import (
        PersistentRecoveryStateMachine,
        RecoveryStateCorruptError,
    )

    path = tmp_path / "state.json"
    path.write_text(json.dumps({"state": "BOGUS", "history": []}))
    with pytest.raises(RecoveryStateCorruptError):
        PersistentRecoveryStateMachine.load(path)
    with pytest.raises(RecoveryStateCorruptError):
        PersistentRecoveryStateMachine(path, state="BOGUS")
    path.unlink()
    # history must not grow unboundedly; use a legal cyclic path
    sm = PersistentRecoveryStateMachine(path)
    cycle = ["READY", "BUSY", "DRAINING", "UNLOADING", "UNLOADED", "LOADING", "VERIFYING"]
    for _ in range(5):
        for step in cycle:
            sm.transition(step)
    assert len(sm.history) <= 100


def test_evidence_manifest_rejects_path_escape(tmp_path):
    # judge Minor-6: a manifest entry with ../ must be flagged, not followed
    from optimizer_platform.modules.runtime_reliability.evidence import verify_manifest

    base = tmp_path / "evidence"
    base.mkdir()
    manifest = base / "SHA256SUMS"
    manifest.write_text("deadbeef  ../outside.txt\n")
    problems = verify_manifest(manifest)
    assert any("escape" in p for p in problems)


def test_evidence_manifest_rejects_symlink_target(tmp_path):
    import hashlib

    from optimizer_platform.modules.runtime_reliability.evidence import verify_manifest
    base = tmp_path / "evidence"
    base.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("outside")
    (base / "linked.txt").symlink_to(outside)
    digest = hashlib.sha256(b"outside").hexdigest()
    manifest = base / "SHA256SUMS"
    manifest.write_text(f"{digest}  linked.txt\n")
    assert any("escape" in issue for issue in verify_manifest(manifest))


def test_drain_anomaly_records_configured_timeout(tmp_path):
    # waited_s is measured elapsed time and the drain consults the deadline.
    from optimizer_platform.modules.runtime_reliability.protection import (
        ActiveRequestRegistry,
    )

    reg = ActiveRequestRegistry()
    reg.enter("r1")
    seen = []
    clock = [0.0]
    def advance(seconds):
        clock[0] += seconds
    assert reg.drain(0.12, clock=lambda: clock[0], anomaly_sink=seen.append, sleep=advance) is False
    assert seen[0].waited_s == pytest.approx(0.12)
    assert ActiveRequestRegistry.drain.__doc__ is not None


def test_drain_waits_for_request_that_finishes_before_deadline():
    reg = ActiveRequestRegistry()
    token = reg.enter("r1")
    clock = [0.0]
    def complete_during_wait(seconds):
        clock[0] += seconds
        reg.complete("r1", token)
    assert reg.drain(1.0, clock=lambda: clock[0], sleep=complete_during_wait) is True


# --- Phase 2: Single GPU Lease Authority (kernel flock + JSON record) -----


def test_authority_mutual_exclusion_and_timeout(tmp_path):
    p = tmp_path / "gpu.auth"
    a1 = GPULeaseAuthority(p, proc=FakeProc())
    r1 = a1.acquire("owner-1", timeout_s=0.0)
    assert r1.generation == 1
    a2 = GPULeaseAuthority(p, proc=FakeProc())
    with pytest.raises(LeaseHeldError):
        a2.acquire("owner-2", timeout_s=0.0)
    a1.release(r1)
    # after release the flock is gone: re-acquire succeeds, generation restarts
    r2 = a2.acquire("owner-2", timeout_s=0.0)
    assert r2.owner == "owner-2" and r2.generation == 1


def test_authority_timeout_waits_then_fails(tmp_path):
    p = tmp_path / "gpu.auth"
    a1 = GPULeaseAuthority(p, proc=FakeProc())
    a1.acquire("holder", timeout_s=0.0)
    a2 = GPULeaseAuthority(p, proc=FakeProc())
    with pytest.raises(LeaseHeldError):
        a2.acquire("late", timeout_s=0.05, poll_s=0.01)


def test_authority_legacy_stale_record_replaced(tmp_path):
    # gpu_0.lock incident shape: released_at record from a previous boot on disk,
    # no live holder at acquire time -> authority overwrites with its own record.
    p = tmp_path / "gpu.auth"
    p.write_text(json.dumps({"resource": "gpu:0", "pid": 2054019,
                             "released_at": "2026-12-23T16:14:53+00:00"}))
    a = GPULeaseAuthority(p, proc=FakeProc())
    r = a.acquire("opencode", timeout_s=0.0)
    assert r.generation == 1  # legacy record carries no generation
    data = json.loads(p.read_text())
    assert data["owner"] == "opencode" and data["pid"] == os.getpid()
    a.release(r)


def test_authority_generation_mismatch_rejects_heartbeat(tmp_path):
    p = tmp_path / "gpu.auth"
    a = GPULeaseAuthority(p, proc=FakeProc())
    r = a.acquire("owner", timeout_s=0.0)
    # tamper: another writer bumps generation on disk
    d = json.loads(p.read_text())
    d["generation"] = 99
    p.write_text(json.dumps(d))
    with pytest.raises(LeaseError):
        a.heartbeat(r)
    with pytest.raises(LeaseError):
        a.release(r)
    a._close()  # stale generation cannot erase the current record


def test_authority_crash_then_reacquire(tmp_path):
    # holder "crashes": close the flock handle WITHOUT release (record left behind)
    p = tmp_path / "gpu.auth"
    a1 = GPULeaseAuthority(p, proc=FakeProc())
    a1.acquire("crashed", timeout_s=0.0)
    a1._handle.close()  # simulate process death: flock released, record stale
    a2 = GPULeaseAuthority(p, proc=FakeProc())
    r2 = a2.acquire("recovery", timeout_s=0.0)  # default probe: boot mismatch -> gone
    assert r2.owner == "recovery"
    assert r2.generation == 2  # same-boot record continues the generation counter


def test_authority_cross_boot_reacquire(tmp_path):
    p = tmp_path / "gpu.auth"
    a1 = GPULeaseAuthority(p, proc=FakeProc(boot="boot-1"))
    a1.acquire("old-boot", timeout_s=0.0)
    a1._handle.close()  # crash across reboot
    a2 = GPULeaseAuthority(p, proc=FakeProc(boot="boot-2"))
    r2 = a2.acquire("new-boot", timeout_s=0.0)
    assert r2.generation == 1  # previous-boot record does not continue generation


def test_authority_record_claims_live_holder_fail_closed(tmp_path):
    p = tmp_path / "gpu.auth"
    now = time.time()
    p.write_text(json.dumps({"owner": "ghost", "pid": 424242, "start_time": "1",
                             "boot_id": "boot-1", "expires_at": now + 100,
                             "generation": 1}))
    a = GPULeaseAuthority(p, proc=FakeProc(boot="boot-1"), holder_probe=lambda r: True)
    with pytest.raises(PidReusedError):
        a.acquire("thief", timeout_s=0.0)


def test_authority_recovery_race_single_winner(tmp_path):
    p = tmp_path / "gpu.auth"
    a1 = GPULeaseAuthority(p, proc=FakeProc())
    a1.acquire("crashed", timeout_s=0.0)
    a1._handle.close()
    winners = []
    auths = []  # keep authorities (and their flock handles) alive across iterations
    for name in ("race-a", "race-b"):
        a = GPULeaseAuthority(p, proc=FakeProc())
        auths.append(a)
        try:
            a.acquire(name, timeout_s=0.1, poll_s=0.01)
            winners.append(name)
        except LeaseHeldError:
            pass
    assert winners == ["race-a"]


def test_authority_unknown_owner_release_and_heartbeat_rejected(tmp_path):
    from dataclasses import replace

    p = tmp_path / "gpu.auth"
    a = GPULeaseAuthority(p, proc=FakeProc())
    r = a.acquire("owner", timeout_s=0.0)
    stranger = replace(r, owner="stranger")
    with pytest.raises(LeaseError):
        a.heartbeat(stranger)
    with pytest.raises(LeaseError):
        a.release(stranger)
    # real owner still works after failed attempts
    a.heartbeat(r)
    a.release(r)


def test_audit_stale_record_with_live_holder(tmp_path):
    import fcntl

    p = tmp_path / "gpu.auth"
    now = time.time()
    p.write_text(json.dumps({"owner": "ghost", "pid": 999999, "start_time": "1",
                             "boot_id": "boot-1", "expires_at": now + 100,
                             "generation": 1}))
    fd = os.open(str(p), os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        report = GPULeaseAuthority.audit(p)
        assert report["holder_pid"] == os.getpid()
        assert report["verdict"] == "stale-record-live-holder"
    finally:
        os.close(fd)


def test_audit_consistent_and_free(tmp_path):
    p = tmp_path / "gpu.auth"
    assert GPULeaseAuthority.audit(p)["verdict"] == "free"
    # empty file (raw-flock style) with no holder is "free", not "corrupt"
    p.write_text("")
    assert GPULeaseAuthority.audit(p)["verdict"] == "free"
    p.unlink()
    a = GPULeaseAuthority(p, proc=FakeProc())
    r = a.acquire("owner", timeout_s=0.0)
    report = GPULeaseAuthority.audit(p)
    assert report["verdict"] == "consistent"
    assert report["holder_pid"] == os.getpid()
    a.release(r)


# --- Repair cycle 2 (judge round-2 N2/N3) ---------------------------------


def test_holder_probe_starttime_parse_pure():
    # judge N2: /proc/<pid>/stat field-22 parse needs direct unit tests
    # (comm may contain spaces and parentheses; rfind(")") anchors the split).
    from optimizer_platform.modules.runtime_reliability.lease import _parse_starttime

    parts = ["S"] + ["0"] * 18 + ["987654"]  # field3 state, then fields 4..21, field22
    line = f"123 (a b) c) {' '.join(parts)}"
    assert _parse_starttime(line) == "987654"
    assert _parse_starttime("123 (comm") is None  # no closing paren -> malformed
    assert _parse_starttime("") is None


def test_holder_probe_live_pid_identity():
    # judge N2: end-to-end probe on the real self pid — pid-reuse shape
    # (same pid, different starttime) must report gone; match must report alive.
    from dataclasses import replace
    from pathlib import Path

    from optimizer_platform.modules.runtime_reliability.lease import (
        LeaseRecord,
        _current_boot_id,
        _default_holder_probe,
        _parse_starttime,
    )

    real_start = _parse_starttime(Path(f"/proc/{os.getpid()}/stat").read_text())
    assert real_start is not None and real_start.isdigit()
    rec = LeaseRecord("t", os.getpid(), real_start, _current_boot_id(), time.time() + 100)
    assert _default_holder_probe(rec) is True
    assert _default_holder_probe(replace(rec, start_time="1")) is False
    assert _default_holder_probe(replace(rec, boot_id="not-current")) is False


def test_authority_release_truncate_preserves_inode(tmp_path):
    # judge N3: release must NOT unlink while the flock is held (flock-on-
    # unlinked-file race window); truncate keeps the inode and closes it.
    p = tmp_path / "gpu.auth"
    a = GPULeaseAuthority(p, proc=FakeProc())
    r = a.acquire("owner", timeout_s=0.0)
    ino_before = p.stat().st_ino
    a.release(r)
    assert p.exists()
    assert p.stat().st_ino == ino_before
    assert p.stat().st_size == 0
    assert GPULeaseAuthority.audit(p)["verdict"] == "free"
    a2 = GPULeaseAuthority(p, proc=FakeProc())
    r2 = a2.acquire("next", timeout_s=0.0)
    assert r2.generation == 1  # released record is gone: fresh generation
    a2.release(r2)
