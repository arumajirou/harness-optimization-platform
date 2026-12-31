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
        l = lease.acquire("w2", 10, owner="w2", wait_seconds=2)
        done.set()
        lease.release(l.token, owner="w2")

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
    # alias without fingerprint -> rejected
    with pytest.raises(AliasMismatch):
        rc.register_alias("alias-missing", "canonical-512k")
    # alias with wrong fingerprint -> rejected
    with pytest.raises(AliasMismatch):
        rc.register_alias("alias-wrong", "canonical-512k", fingerprint="fp-xyz")
    # matching fingerprint -> accepted
    rc.register_alias("alias-ok", "canonical-512k", fingerprint="fp-abc")
    assert rc.resolve_alias("alias-ok") == "canonical-512k"
    # unregistered fingerprinted canonical still allows fingerprint-free alias
    rc.register_alias("plain-alias", "other-model")
    assert rc.resolve_alias("plain-alias") == "other-model"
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