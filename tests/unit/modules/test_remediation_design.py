"""TDD design-verification tests for RUNTIME RELIABILITY REMEDIATION DESIGN (T1-T13).

Pure-function design rules from:
- MODEL_ID_NORMALIZATION.md (identity tuple, alias uniqueness, adapter identity)
- SESSION_MODEL_POLICY.md (pinning, restoration, conflict, ctx adoption)
- PR69_INTEGRATION_PLAN.md (queue/lease/readiness/recovery/state machine)

No SDK/DB/GPU/network. RED-first: modules imported inside tests until implemented.
"""
import pytest


def test_t1_canonicalization():
    from optimizer_platform.modules.remediation_design.canonical import (
        AdapterSpec,
        IdentityTuple,
        canonical_id,
    )

    base = {
        "weights": "/w/Swift-Qwen4-35B-A3B-NVFP4.basalt",
        "kv": "int8",
        "quant": "nvfp4",
        "engine_release": "v0.12.0",
    }
    t192 = IdentityTuple(adapters=(), max_context=196608, **base)
    t512 = IdentityTuple(adapters=(), max_context=524288, **base)
    # ctx difference -> different identity
    assert canonical_id(t192) != canonical_id(t512)
    # same tuple -> same identity (name is not part of the tuple)
    assert canonical_id(t192) == canonical_id(t192)
    # adapter difference -> different identity
    harness = AdapterSpec(file="/a/dymoo-harness.gguf", scale=0.6)
    t192h = IdentityTuple(adapters=(harness,), max_context=196608, **base)
    assert canonical_id(t192h) != canonical_id(t192)
    # 4 ctx x 2 adapter combos -> 8 distinct identities
    combos = {
        canonical_id(IdentityTuple(adapters=ad, max_context=c, **base))
        for c in (131072, 196608, 262144, 524288)
        for ad in ((), (harness,))
    }
    assert len(combos) == 8
    # adapter order inside tuple must not matter (canonicalized internally)
    t_rev = IdentityTuple(adapters=(harness,), max_context=196608, **base)
    assert canonical_id(t_rev) == canonical_id(t192h)


def test_t2_alias_uniqueness():
    from optimizer_platform.modules.remediation_design.registry import (
        AliasCollisionError,
        CanonicalRegistry,
    )

    reg = CanonicalRegistry()
    reg.add(canonical_id="cid192", entry_id="e-plain-192", aliases=("swift-qwen4-192k", "qwen4-192k"))
    reg.add(canonical_id="cid512", entry_id="e-plain-512", aliases=("swift-qwen4-512k",))
    # duplicate canonical_id on a different entry -> collision
    with pytest.raises(AliasCollisionError):
        reg.add(canonical_id="cid192", entry_id="e-dup", aliases=("x",))
    # alias reused across entries -> collision
    with pytest.raises(AliasCollisionError):
        reg.add(canonical_id="cid256", entry_id="e-256", aliases=("swift-qwen4-192k",))
    # resolution works
    assert reg.resolve("swift-qwen4-512k") == "cid512"
    assert reg.resolve("qwen4-192k") == "cid192"


def test_t3_session_pinning():
    from optimizer_platform.modules.remediation_design.session_policy import (
        ImplicitSwitchRejected,
        SessionPolicy,
    )

    pol = SessionPolicy()
    pol.pin("s1", "cid-192k")
    assert pol.request("s1", "cid-192k") == "cid-192k"
    with pytest.raises(ImplicitSwitchRejected):
        pol.request("s1", "cid-512k")
    # explicit escalation is the only switch path
    pol.escalate("s1", "cid-512k")
    assert pol.request("s1", "cid-512k") == "cid-512k"


def test_t4_session_restoration():
    from optimizer_platform.modules.remediation_design.session_policy import (
        ImplicitSwitchRejected,
        MissingSessionRecord,
        SessionPolicy,
    )

    pol = SessionPolicy()
    pol.pin("s1", "cid-192k")
    rec = pol.to_record("s1")
    pol2 = SessionPolicy()
    pol2.restore("s1", rec)
    # steady rules active after restore
    assert pol2.request("s1", "cid-192k") == "cid-192k"
    with pytest.raises(ImplicitSwitchRejected):
        pol2.request("s1", "cid-512k")
    # missing record -> caller must run admission (no silent old value)
    pol3 = SessionPolicy()
    with pytest.raises(MissingSessionRecord):
        pol3.restore("s-unknown", None)


def test_t5_agent_conflict():
    from optimizer_platform.modules.remediation_design.session_policy import (
        ImplicitSwitchRejected,
        SessionPolicy,
    )

    pol = SessionPolicy()
    pol.pin("s1", "cid-pin")
    drift = pol.check_agent_conflict("s1", agent_model="cid-agent")
    # pin wins and drift is recorded
    assert drift is not None
    assert drift.session_value == "cid-pin"
    assert drift.agent_value == "cid-agent"
    # agent model does not override the pin
    with pytest.raises(ImplicitSwitchRejected):
        pol.request("s1", "cid-agent")


def test_t6_ctx_compatibility():
    from optimizer_platform.modules.remediation_design.canonical import AdapterSpec
    from optimizer_platform.modules.remediation_design.session_policy import (
        RequiredContext,
        ResidentTuple,
        adopt_or_escalate,
    )

    harness = AdapterSpec(file="/a/h.gguf", scale=0.6)
    # resident ctx >= required, adapter match -> adopt
    assert adopt_or_escalate(RequiredContext(ctx=100_000, adapters=()), ResidentTuple(ctx=196608, adapters=())) == "adopt"
    # required > resident ctx -> escalate
    assert adopt_or_escalate(RequiredContext(ctx=200_000, adapters=()), ResidentTuple(ctx=131072, adapters=())) == "escalate"
    # adapter mismatch -> escalate even when ctx fits
    assert adopt_or_escalate(RequiredContext(ctx=100_000, adapters=(harness,)), ResidentTuple(ctx=196608, adapters=())) == "escalate"


def test_t7_adapter_identity():
    from optimizer_platform.modules.remediation_design.canonical import (
        AdapterSpec,
        IdentityTuple,
        canonical_id,
    )

    base = {
        "weights": "/w/NVFP4.basalt",
        "kv": "int8",
        "quant": "nvfp4",
        "engine_release": "v0.12.0",
    }
    plain = IdentityTuple(adapters=(), max_context=196608, **base)
    a06 = AdapterSpec(file="/a/h.gguf", scale=0.6)
    a10 = AdapterSpec(file="/a/h.gguf", scale=1.0)
    a_other = AdapterSpec(file="/a/other.gguf", scale=0.6)
    ids = {
        canonical_id(plain),
        canonical_id(IdentityTuple(adapters=(a06,), max_context=196608, **base)),
        canonical_id(IdentityTuple(adapters=(a10,), max_context=196608, **base)),
        canonical_id(IdentityTuple(adapters=(a_other,), max_context=196608, **base)),
    }
    # no-adapter, scale 0.6, scale 1.0, other-file are all distinct
    assert len(ids) == 4


def test_t8_concurrent_switching():
    from optimizer_platform.modules.remediation_design.switching import (
        SwitchCoordinator,
        SwitchRequest,
    )

    coord = SwitchCoordinator()
    reqs = [
        SwitchRequest(session="sA", target="cid-512k"),
        SwitchRequest(session="sB", target="cid-192k"),
    ]
    # healthy: one deterministic serialized switch plan
    plan = coord.plan(reqs, resident="cid-plain", active_requests=0, lease_free=True, breaker_open=False)
    assert not any(d.blocked for d in plan)
    assert [d.session for d in plan] == ["sA", "sB"]  # arrival order preserved
    # breaker open -> everything blocked (loopguard)
    plan2 = coord.plan(reqs, resident="cid-plain", active_requests=0, lease_free=True, breaker_open=True)
    assert all(d.blocked for d in plan2)
    # lease held by another -> blocked (fail-closed)
    plan3 = coord.plan(reqs, resident="cid-plain", active_requests=0, lease_free=False, breaker_open=False)
    assert all(d.blocked for d in plan3)
    # in-flight requests -> deferred (no unload while active)
    plan4 = coord.plan(reqs, resident="cid-plain", active_requests=2, lease_free=True, breaker_open=False)
    assert all(d.blocked for d in plan4)


def test_t9_request_queue():
    from optimizer_platform.modules.remediation_design.switching import (
        GuardedUnloadGate,
    )

    gate = GuardedUnloadGate()
    gate.enter("r1")
    gate.enter("r2")
    assert not gate.can_unload()
    gate.complete("r1")
    assert not gate.can_unload()  # r2 still in flight
    gate.complete("r2")
    assert gate.can_unload()
    # FIFO order of queued requests is preserved
    gate.enqueue("q1")
    gate.enqueue("q2")
    gate.enqueue("q3")
    assert gate.next_in_queue() == ["q1", "q2", "q3"]


def test_t10_lease_conflict():
    from optimizer_platform.modules.remediation_design.lease_model import (
        LeaseHeldError,
        LeaseRecord,
        PidReusedError,
        acquire,
    )

    now = 100.0
    boot = "boot-1"

    def alive(pid):
        return True

    def dead(pid):
        return False

    rec = LeaseRecord(owner="alice", pid=10, start_time="s1", boot_id=boot, expires_at=200.0)
    # same owner within term -> renew
    r = acquire(rec, owner="alice", pid=10, start_time="s1", now=now, boot_id=boot, process_alive=alive)
    assert r.renewed and r.owner == "alice"
    # different owner while held -> fail-closed
    with pytest.raises(LeaseHeldError):
        acquire(rec, owner="bob", pid=11, start_time="s2", now=now, boot_id=boot, process_alive=alive)
    # expired but recorded process still alive -> pid-reuse protection
    expired = LeaseRecord(owner="alice", pid=10, start_time="s1", boot_id=boot, expires_at=50.0)
    with pytest.raises(PidReusedError):
        acquire(expired, owner="alice", pid=10, start_time="s1", now=now, boot_id=boot, process_alive=alive)
    # expired and recorded process dead (same boot) -> reclaim
    r2 = acquire(expired, owner="carol", pid=12, start_time="s3", now=now, boot_id=boot, process_alive=dead)
    assert r2.reclaimed and r2.owner == "carol"
    # previous boot record -> reclaimable even before expiry
    prev = LeaseRecord(owner="old", pid=99, start_time="sx", boot_id="boot-0", expires_at=200.0)
    r3 = acquire(prev, owner="carol", pid=12, start_time="s3", now=now, boot_id=boot, process_alive=alive)
    assert r3.reclaimed and r3.owner == "carol"


def test_t11_readiness_identity():
    from optimizer_platform.modules.remediation_design.readiness_identity import (
        PublishIdentityMismatch,
        ReadinessError,
        assert_publish_identity,
        require_ready,
        verify_ready,
    )

    # health 200 alone is NOT ready
    assert verify_ready(True, False) is False
    assert verify_ready(True, True) is True
    assert verify_ready(False, True) is False
    with pytest.raises(ReadinessError):
        require_ready(True, False, "health-only publish")
    # publish guard: served identity must equal requested canonical id
    assert_publish_identity("cid-1", "cid-1")
    with pytest.raises(PublishIdentityMismatch):
        assert_publish_identity("cid-1", "cid-2")


def test_t12_failed_switching_recovery():
    from optimizer_platform.modules.remediation_design.switching import RecoveryPlanner

    plan = RecoveryPlanner(resident="cid-plain", retry_budget=2)
    # failures never change the resident
    assert plan.record_failure() == "cid-plain"
    assert plan.record_failure() == "cid-plain"
    # budget exhausted -> stop (no infinite loop), terminal state BLOCKED
    assert plan.should_stop()
    assert plan.terminal_state() == "BLOCKED"
    # success path: budget not exhausted, resident updated
    plan2 = RecoveryPlanner(resident="cid-plain", retry_budget=2)
    plan2.record_success("cid-512k")
    assert not plan2.should_stop()
    assert plan2.resident == "cid-512k"


def test_t13_long_running_transitions():
    from optimizer_platform.modules.remediation_design.state_machine import (
        STATES,
        IllegalTransition,
        RecoveryStateMachine,
    )

    assert len(STATES) == 12
    sm = RecoveryStateMachine()
    # legal load cycle x5 (long-running)
    for _ in range(5):
        sm.transition("LOADING")
        sm.transition("READY")
        sm.transition("RESIDENT")
        sm.transition("DRAINING")
        sm.transition("UNLOADING")
        sm.transition("UNLOADED")
        sm.reset()
    # illegal skip: IDLE -> READY
    sm2 = RecoveryStateMachine()
    with pytest.raises(IllegalTransition):
        sm2.transition("READY")
    # illegal: UNLOADED -> RESIDENT
    sm3 = RecoveryStateMachine()
    sm3.transition("LOADING")
    sm3.transition("READY")
    sm3.transition("RESIDENT")
    sm3.transition("DRAINING")
    sm3.transition("UNLOADING")
    sm3.transition("UNLOADED")
    with pytest.raises(IllegalTransition):
        sm3.transition("RESIDENT")
    # persistence roundtrip across "crash"
    sm4 = RecoveryStateMachine()
    sm4.transition("LOADING")
    restored = RecoveryStateMachine.from_state(sm4.to_dict())
    assert restored.state == "LOADING"
    restored.transition("READY")  # continues legally
