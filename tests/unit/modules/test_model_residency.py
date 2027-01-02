"""CPU-only unit tests for the P0 model-residency controls (Issue #60)."""

import threading

import pytest

from optimizer_platform.modules.operations.model_residency import (
    AliasMismatch,
    BoundedModelQueue,
    CancellationToken,
    CircuitBreaker,
    CircuitOpen,
    DrainTimeout,
    GpuLease,
    LeaseDenied,
    LeaseWaitTimeout,
    ModelAffinity,
    ModelResidencyGuard,
    QueueOverflow,
    QueueTimeout,
    RequestAttribution,
    RequestCancelled,
    ResidencyController,
    TransitionController,
    TransitionDenied,
    UnauthorizedTransition,
    Violation,
)


class FakeClock:
    def __init__(self):
        self.t = 1000.0
        self.lock = threading.Lock()

    def __call__(self):
        with self.lock:
            return self.t

    def advance(self, dt):
        with self.lock:
            self.t += dt


def test_guard_detects_unexpected_unload():
    g = ModelResidencyGuard()
    g.set_expected(["m1", "m2"])
    assert g.observe({"m1": 11, "m2": 12}) == []
    events = g.observe({"m1": 11})
    assert [e.kind for e in events] == [Violation.UNEXPECTED_UNLOAD]
    assert "m2" in events[0].detail


def test_guard_detects_pid_replacement():
    g = ModelResidencyGuard()
    g.set_expected(["m1"])
    g.observe({"m1": 11})
    events = g.observe({"m1": 99})
    assert [e.kind for e in events] == [Violation.BACKEND_PID_REPLACEMENT]


def test_guard_authorized_unload_is_silent():
    g = ModelResidencyGuard()
    g.set_expected(["m1"])
    g.observe({"m1": 11})
    g.authorize_unload("m1")
    assert g.observe({}) == []


def test_affinity_is_fail_closed_and_never_substitutes():
    a = ModelAffinity()
    a.bind("ordinary-work", "swift-selected-harness-512k")
    with pytest.raises(UnauthorizedTransition):
        a.resolve("ordinary-work", "some-other-model")
    assert a.events and a.events[-1].kind == Violation.UNAUTHORIZED_SWITCH
    # matching request passes; unbound workload passes through
    assert a.resolve("ordinary-work", "swift-selected-harness-512k") == "swift-selected-harness-512k"
    assert a.resolve("other-work", "anything") == "anything"
    # designated model used when none requested
    assert a.resolve("ordinary-work", None) == "swift-selected-harness-512k"


def test_attribution_records():
    clock = FakeClock()
    r = RequestAttribution(clock=clock)
    rec = r.attribute(request_id="q1", session_id="s1", workload="w", model="m")
    assert rec["ts"] == 1000.0
    assert r.records == [rec]


def test_bounded_queue_overflow():
    clock = FakeClock()
    q = BoundedModelQueue(2, clock=clock)
    q.enqueue("a")
    q.enqueue("b")
    with pytest.raises(QueueOverflow):
        q.enqueue("c")
    assert q.dequeue() == "a"
    q.enqueue("c")  # space freed
    assert sorted(q.items) == ["b", "c"]


def test_queue_fairness_serves_least_served_model_first():
    clock = FakeClock()
    q = BoundedModelQueue(4, clock=clock)
    q.enqueue("a")  # t0
    q.enqueue("a")  # t0 (later)
    q.enqueue("b")  # t0 (latest)
    # all models served 0 -> tie broken by earliest enqueue
    assert q.dequeue() == "a"
    # now a served=1, b served=0 -> b goes first despite later enqueue
    q.enqueue("a")
    assert q.dequeue() == "b"
    assert q.dequeue() == "a"
    assert q.dequeue() == "a"


def test_queue_deadline_drop():
    clock = FakeClock()
    q = BoundedModelQueue(2, clock=clock)
    q.enqueue("slow", deadline=1010.0)
    q.enqueue("fast")
    clock.advance(20)  # now 1020 > deadline
    assert q.dequeue() == "fast"
    assert any(e.kind == Violation.QUEUE_TIMEOUT for e in q.events)


def test_lease_budget_and_expiry():
    clock = FakeClock()
    lease = GpuLease(budget_mib=1000, ttl_seconds=60, clock=clock, exclusive=False)
    l1 = lease.acquire("m1", 600)
    with pytest.raises(LeaseDenied):
        lease.acquire("m2", 500)
    clock.advance(61)
    with pytest.raises(LeaseDenied):
        lease.renew(l1.token)  # expired -> denied


def test_lease_exclusive_and_bounded_wait():
    lease = GpuLease(budget_mib=4096, ttl_seconds=60, exclusive=True, poll_seconds=0.001)
    l1 = lease.acquire("m1", 100, owner="req-1")
    with pytest.raises(LeaseDenied):
        lease.acquire("m2", 100, wait_seconds=0)
    with pytest.raises(LeaseWaitTimeout):
        lease.acquire("m3", 100, owner="req-3", wait_seconds=0.01)
    lease.release(l1.token, owner="req-1")
    l2 = lease.acquire("m2", 100, owner="req-2", wait_seconds=0.05)
    assert l2.model == "m2"
    lease.release(l2.token, owner="req-2")


def test_lease_concurrent_acquire_is_mutually_exclusive():
    lease = GpuLease(budget_mib=4096, ttl_seconds=5, exclusive=True, poll_seconds=0.001)
    lease.acquire("w1", 10, owner="w1")
    done = threading.Event()

    def w2():
        held = lease.acquire("w2", 10, owner="w2", wait_seconds=2)
        done.set()
        lease.release(held.token, owner="w2")

    t = threading.Thread(target=w2)
    t.start()
    assert not done.wait(0.05)  # w2 must block while w1 holds
    holder_token = next(iter(lease.active))
    lease.release(holder_token, owner="w1")
    assert done.wait(2)
    t.join()
    assert lease.active == {}


def test_lease_release_wrong_owner_denied():
    lease = GpuLease(budget_mib=100, ttl_seconds=5, exclusive=True)
    l1 = lease.acquire("m1", 10, owner="req-1")
    with pytest.raises(LeaseDenied):
        lease.release(l1.token, owner="someone-else")
    lease.release(l1.token, owner="req-1")
    assert lease.active == {}


def test_transition_one_time_request_bound_and_expiring():
    clock = FakeClock()
    tc = TransitionController(clock=clock, default_ttl_seconds=30)
    with pytest.raises(TransitionDenied):
        tc.authorize(frm="a", to="b", approver="", reason="")
    rec = tc.authorize(frm="a", to="b", approver="az", reason="planned restart", request_id="r1")
    assert tc.is_authorized("a", "b")
    # consumed exactly once
    tc.consume("r1", "a", "b")
    assert not tc.is_authorized("a", "b")
    with pytest.raises(TransitionDenied):
        tc.consume("r1", "a", "b")  # replay rejected
    # different request id cannot consume another request's approval
    tc.authorize(frm=None, to="c", approver="az", reason="x", request_id="r2")
    with pytest.raises(TransitionDenied):
        tc.consume("other", None, "c")
    # expired approval rejected
    tc.authorize(frm=None, to="d", approver="az", reason="x", request_id="r3", ttl_seconds=5)
    clock.advance(6)
    with pytest.raises(TransitionDenied):
        tc.consume("r3", None, "d")
    assert rec.token > 0


def test_controller_alias_fingerprint_fail_closed():
    rc = ResidencyController(budget_mib=2048, ttl_seconds=300, queue_maxsize=4)
    rc.register_model_fingerprint("canonical-512k", "fp-abc")
    # P0-04: alias omitting the fingerprint inherits the verified canonical one
    rc.register_alias("alias-inherit", "canonical-512k")
    assert rc.resolve_alias("alias-inherit") == "canonical-512k"
    # alias with wrong fingerprint -> rejected
    with pytest.raises(AliasMismatch):
        rc.register_alias("alias-wrong", "canonical-512k", fingerprint="fp-xyz")
    # matching fingerprint -> accepted
    rc.register_alias("alias-ok", "canonical-512k", fingerprint="fp-abc")
    assert rc.resolve_alias("alias-ok") == "canonical-512k"
    # P0-04: fingerprint-free canonical -> alias rejected (no unverified identity)
    with pytest.raises(AliasMismatch):
        rc.register_alias("plain-alias", "other-model")
    assert any(e.kind == Violation.ALIAS_FINGERPRINT_MISMATCH for e in rc.violations())


def test_controller_dispatch_happy_path_and_attribution():
    rc = ResidencyController(budget_mib=2048, ttl_seconds=300, queue_maxsize=4)
    out = rc.dispatch(
        request_id="q1", session_id="s1", workload="w", model="m1", execute=lambda: "done", vram_mib=100
    )
    assert out == "done"
    assert rc.attribution.records[0]["model"] == "m1"
    assert rc.leases.active == {}


def test_controller_dispatch_rejects_unauthorized_and_cancels():
    rc = ResidencyController(budget_mib=2048, ttl_seconds=300, queue_maxsize=4)
    rc.affinity.bind("w", "designated")
    with pytest.raises(UnauthorizedTransition):
        rc.dispatch(request_id="q", session_id="s", workload="w", model="intruder", execute=lambda: "x")
    tok = CancellationToken()
    tok.cancel()
    with pytest.raises(RequestCancelled):
        rc.dispatch(request_id="q2", session_id="s", workload="w", model="m", execute=lambda: "x", token=tok)


def test_controller_circuit_breaker_opens_and_recovers():
    clock = FakeClock()
    rc = ResidencyController(
        budget_mib=100, ttl_seconds=5, queue_maxsize=1, clock=clock, breaker_threshold=2, breaker_cooldown_seconds=10
    )

    def boom():
        raise RuntimeError("backend down")

    for _ in range(2):
        with pytest.raises(RuntimeError):
            rc.dispatch(request_id="q", session_id="s", workload="w", model="m", execute=boom)
    with pytest.raises(CircuitOpen):
        rc.dispatch(request_id="q", session_id="s", workload="w", model="m", execute=lambda: "x")
    clock.advance(11)  # cooldown -> half-open, next success closes it
    assert rc.dispatch(request_id="q", session_id="s", workload="w", model="m", execute=lambda: "x") == "x"
    assert rc.breaker.state == "closed"


def test_controller_drain_bounds_and_rejects_new_work():
    clock = FakeClock()
    rc = ResidencyController(budget_mib=100, ttl_seconds=5, queue_maxsize=1, clock=clock)
    rc.begin_drain()
    with pytest.raises(DrainTimeout):
        rc.dispatch(request_id="q", session_id="s", workload="w", model="m", execute=lambda: "x")
    rc2 = ResidencyController(budget_mib=100, ttl_seconds=5, queue_maxsize=1)
    rc2.drain(timeout_seconds=0.05, poll_seconds=0.005)  # nothing active -> immediate


def test_circuit_breaker_unit():
    clock = FakeClock()
    cb = CircuitBreaker(threshold=2, cooldown_seconds=5, clock=clock)
    assert cb.state == "closed"
    cb.record_failure()
    assert cb.state == "closed"
    cb.record_failure()
    assert cb.state == "open"
    with pytest.raises(CircuitOpen):
        cb.guard()
    clock.advance(6)
    assert cb.state == "half-open"
    cb.record_success()
    assert cb.state == "closed"


def test_queue_timeout_exception_type_exists():
    assert issubclass(QueueTimeout, Exception)


# --- Issue #60 audit fixes: negative controls and concurrency (P0/P1) ---


def test_strict_mode_rejects_unfingerprinted_model_and_zero_vram():
    rc = ResidencyController(budget_mib=2048, ttl_seconds=300, queue_maxsize=4, strict=True)
    rc.register_model_fingerprint("known", "fp-1")
    with pytest.raises(UnauthorizedTransition):
        rc.dispatch(request_id="q", session_id="s", workload="w", model="unknown", execute=lambda: "x", vram_mib=10)
    with pytest.raises(LeaseDenied):
        rc.dispatch(request_id="q", session_id="s", workload="w", model="known", execute=lambda: "x", vram_mib=0)
    # P0-03 non-strict compatibility: zero vram still skips the lease
    rc2 = ResidencyController(budget_mib=2048, ttl_seconds=300, queue_maxsize=4)
    assert rc2.dispatch(request_id="q", session_id="s", workload="w", model="m", execute=lambda: "x") == "x"


def test_dispatch_transition_requires_one_time_approval():
    rc = ResidencyController(budget_mib=2048, ttl_seconds=300, queue_maxsize=4)
    assert rc.dispatch(request_id="r1", session_id="s", workload="w", model="mA", execute=lambda: "a") == "a"
    assert rc.resident_model == "mA"
    # unapproved switch rejected (P1-03)
    with pytest.raises(TransitionDenied):
        rc.dispatch(request_id="r2", session_id="s", workload="w", model="mB", execute=lambda: "b")
    # approved switch consumed exactly once; replay of the same approval denied
    rc.transitions.authorize(frm="mA", to="mB", approver="az", reason="planned", request_id="r2")
    assert rc.dispatch(request_id="r2", session_id="s", workload="w", model="mB", execute=lambda: "b") == "b"
    assert rc.resident_model == "mB"
    with pytest.raises(TransitionDenied):
        rc.dispatch(request_id="r3", session_id="s", workload="w", model="mA", execute=lambda: "a")
    # unrelated approval (different request id) cannot be consumed
    rc.transitions.authorize(frm="mB", to="mA", approver="az", reason="x", request_id="other")
    with pytest.raises(TransitionDenied):
        rc.dispatch(request_id="r4", session_id="s", workload="w", model="mA", execute=lambda: "a")


def test_dispatch_uses_bounded_queue_with_retry_and_single_execution():
    calls = []

    def execute():
        calls.append(1)
        return "ok"

    rc = ResidencyController(budget_mib=100, ttl_seconds=5, queue_maxsize=2, max_admission_retries=2)
    # occupy the exclusive lease so the first admission is denied, then free it
    holder = rc.leases.acquire("other", 10, owner="holder")
    result = None

    def release_soon():
        import time as _t

        _t.sleep(0.05)
        rc.leases.release(holder.token, owner="holder")

    threading.Thread(target=release_soon).start()
    result = rc.dispatch(
        request_id="q",
        session_id="s",
        workload="w",
        model="m",
        execute=execute,
        vram_mib=10,
        lease_wait_seconds=2,
    )
    assert result == "ok"
    assert calls == [1]  # P1-06: execute ran exactly once despite admission retries
    assert rc.leases.active == {}
    assert rc.queue.items == []  # P1-02: admission cleaned up


def test_dispatch_queue_deadline_and_cancellation_cleanup():
    rc = ResidencyController(budget_mib=10, ttl_seconds=5, queue_maxsize=2, max_admission_retries=0)
    holder = rc.leases.acquire("other", 10, owner="holder")
    with pytest.raises(LeaseWaitTimeout):
        rc.dispatch(
            request_id="q",
            session_id="s",
            workload="w",
            model="m",
            execute=lambda: "x",
            vram_mib=5,
            lease_wait_seconds=0.02,
        )
    assert rc.queue.items == []  # cancelled/expired item removed
    rc.leases.release(holder.token, owner="holder")

    rc2 = ResidencyController(budget_mib=10, ttl_seconds=5, queue_maxsize=2, max_admission_retries=0)
    holder2 = rc2.leases.acquire("other", 10, owner="holder")
    tok = CancellationToken()

    def cancel_soon():
        import time as _t

        _t.sleep(0.03)
        tok.cancel()

    threading.Thread(target=cancel_soon).start()
    with pytest.raises((RequestCancelled, LeaseWaitTimeout)):
        rc2.dispatch(
            request_id="q",
            session_id="s",
            workload="w",
            model="m",
            execute=lambda: "x",
            token=tok,
            vram_mib=5,
            lease_wait_seconds=1,
        )
    assert rc2.queue.items == []
    rc2.leases.release(holder2.token, owner="holder")


def test_lease_held_while_execution_runs_and_released_after():
    rc = ResidencyController(budget_mib=1024, ttl_seconds=30, queue_maxsize=2)
    observed = {}

    def execute():
        observed["active_during"] = len(rc.leases.active)
        return "x"

    rc.dispatch(request_id="q", session_id="s", workload="w", model="m", execute=execute, vram_mib=64)
    assert observed["active_during"] == 1  # P1-01: protection held during the call
    assert rc.leases.active == {}


def test_drain_gate_and_active_accounting_are_atomic():
    rc = ResidencyController(budget_mib=1024, ttl_seconds=30, queue_maxsize=2)
    started = threading.Event()
    proceed = threading.Event()

    def execute():
        started.set()
        proceed.wait(2)
        return "x"

    t = threading.Thread(
        target=lambda: rc.dispatch(request_id="q", session_id="s", workload="w", model="m", execute=execute, vram_mib=8)
    )
    t.start()
    assert started.wait(2)
    rc.begin_drain()
    with pytest.raises(DrainTimeout):
        rc.dispatch(request_id="q2", session_id="s", workload="w", model="m", execute=lambda: "x")
    # P1-05: the in-flight request is counted, so drain waits instead of racing
    drained = threading.Event()

    def drain():
        rc.drain(timeout_seconds=2, poll_seconds=0.01)
        drained.set()

    threading.Thread(target=drain).start()
    assert not drained.wait(0.05)
    proceed.set()
    t.join(2)
    assert drained.wait(2)


# --- v3.2 items A-E: race, transactional transition, lease protection ---


def test_item_a_stale_transition_observation_rejected_after_admission():
    rc = ResidencyController(budget_mib=1024, ttl_seconds=30, queue_maxsize=2)
    assert rc.dispatch(request_id="r1", session_id="s", workload="w", model="mA", execute=lambda: "a") == "a"
    # r2 observes resident mA (approved to mB) but stalls waiting for the GPU
    # lease; meanwhile an unapproved switch confirms mC; r2's post-admission
    # revalidation must reject the stale observation.
    holder = rc.leases.acquire("hold", 8, owner="h")
    errors: list[BaseException] = []

    def r2():
        try:
            rc.dispatch(
                request_id="r2", session_id="s", workload="w", model="mB",
                execute=lambda: "b", vram_mib=8, lease_wait_seconds=2,
            )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    rc.transitions.authorize(frm="mA", to="mB", approver="az", reason="x", request_id="r2")
    t2 = threading.Thread(target=r2)
    t2.start()
    import time as _t

    _t.sleep(0.08)  # r2 is now blocked on the held lease
    with rc._lock:  # deterministic: simulate the unapproved r3 switch confirming
        rc._resident = "mC"
    rc.leases.release(holder.token, owner="h")
    t2.join(3)
    assert errors and isinstance(errors[0], TransitionDenied)
    assert rc.resident_model == "mC"


def test_item_b_transition_confirms_only_after_ready_check_and_rolls_back():
    ok = ResidencyController(budget_mib=1024, ttl_seconds=30, queue_maxsize=2, ready_check=lambda m: m == "mB")
    ok.dispatch(request_id="r1", session_id="s", workload="w", model="mA", execute=lambda: "a")
    ok.transitions.authorize(frm="mA", to="mB", approver="az", reason="x", request_id="r2")
    assert ok.dispatch(request_id="r2", session_id="s", workload="w", model="mB", execute=lambda: "b") == "b"
    assert ok.resident_model == "mB"  # confirmed only after readiness verification
    bad = ResidencyController(budget_mib=1024, ttl_seconds=30, queue_maxsize=2, ready_check=lambda m: False)
    bad.dispatch(request_id="r1", session_id="s", workload="w", model="mA", execute=lambda: "a")
    bad.transitions.authorize(frm="mA", to="mB", approver="az", reason="x", request_id="r2")
    with pytest.raises(UnauthorizedTransition):
        bad.dispatch(request_id="r2", session_id="s", workload="w", model="mB", execute=lambda: "b")
    assert bad.resident_model == "mA"  # rolled back to the old confirmed resident


def test_item_c_in_use_lease_survives_ttl_expiry():
    import time as _t

    lease_mgr = GpuLease(budget_mib=1024, ttl_seconds=0.05)
    lease = lease_mgr.acquire("m", 64, owner="r1")
    lease_mgr.set_in_use(lease.token, True, owner="r1")
    _t.sleep(0.12)  # TTL would have expired an idle lease
    # a second exclusive acquire must still be denied: protection held
    with pytest.raises(LeaseDenied):
        lease_mgr.acquire("other", 64, owner="r2")
    # once the call finishes, the lease reverts to TTL semantics
    lease_mgr.set_in_use(lease.token, False, owner="r1")
    _t.sleep(0.06)
    # expired idle lease is swept; a fresh acquire now succeeds
    assert lease_mgr.acquire("other", 64, owner="r2").model == "other"
    assert lease.token not in lease_mgr.active


def test_item_e_unattributed_identity_is_not_verified():
    rc = ResidencyController(budget_mib=1024, ttl_seconds=30, queue_maxsize=2)
    rec = rc.attribution.attribute(request_id="q", session_id="unattributed", workload="unattributed", model="m")
    assert rec["verified"] is False
    rec2 = rc.attribution.attribute(request_id="q2", session_id="sess-9", workload="kanban", model="m")
    assert rec2["verified"] is True