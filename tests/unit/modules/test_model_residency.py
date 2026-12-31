"""CPU-only unit tests for the P0 model-residency controls."""

import pytest

from optimizer_platform.modules.operations.model_residency import (
    BoundedModelQueue,
    GpuLease,
    LeaseDenied,
    ModelAffinity,
    ModelResidencyGuard,
    QueueOverflow,
    RequestAttribution,
    ResidencyController,
    TransitionController,
    TransitionDenied,
    Violation,
)


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def advance(self, dt):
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


def test_affinity_flags_unauthorized_switch():
    a = ModelAffinity()
    a.bind("ordinary-work", "swift-selected-harness-512k")
    model, ev = a.resolve("ordinary-work", "some-other-model")
    assert model == "swift-selected-harness-512k"
    assert ev is not None and ev.kind == Violation.UNAUTHORIZED_SWITCH
    assert a.resolve("ordinary-work", "swift-selected-harness-512k")[1] is None


def test_attribution_records():
    clock = FakeClock()
    r = RequestAttribution(clock=clock)
    rec = r.attribute(request_id="q1", session_id="s1", workload="w", model="m")
    assert rec["ts"] == 1000.0
    assert r.records == [rec]


def test_bounded_queue_overflow():
    q = BoundedModelQueue(2)
    q.enqueue("a")
    q.enqueue("b")
    with pytest.raises(QueueOverflow):
        q.enqueue("c")
    assert q.dequeue() == "a"
    q.enqueue("c")  # space freed
    assert q.items == ["b", "c"]


def test_lease_budget_and_expiry():
    clock = FakeClock()
    lease = GpuLease(budget_mib=1000, ttl_seconds=60, clock=clock)
    l1 = lease.acquire("m1", 600)
    with pytest.raises(LeaseDenied):
        lease.acquire("m2", 500)
    clock.advance(61)
    with pytest.raises(LeaseDenied):
        lease.renew(l1.token)  # expired -> denied


def test_transition_requires_approval():
    tc = TransitionController()
    with pytest.raises(TransitionDenied):
        tc.authorize(frm="a", to="b", approver="", reason="")
    rec = tc.authorize(frm="a", to="b", approver="az", reason="planned restart")
    assert tc.is_authorized("a", "b")
    assert not tc.is_authorized(None, "b")


def test_controller_alias_and_violations():
    rc = ResidencyController(budget_mib=2048, ttl_seconds=300, queue_maxsize=4)
    rc.register_alias("swift-qwen4-35b-a3b-lora-opt-20261230194527-3039644-512k", "swift-selected-harness-512k")
    assert rc.resolve_alias("swift-qwen4-35b-a3b-lora-opt-20261230194527-3039644-512k") == "swift-selected-harness-512k"
    rc.guard.set_expected(["swift-selected-harness-512k"])
    rc.guard.observe({"swift-selected-harness-512k": 3088151})
    assert rc.violations() == []