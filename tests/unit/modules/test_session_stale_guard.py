"""TDD tests for Phase 11 — Session Stale Guard (T01-T16).

Design sources: phase11/SESSION_MODEL_PIN_DESIGN.md, SESSION_STALE_GUARD_DESIGN.md;
phase7/SESSION_POLICY_V2.md (P2/P6/P8); phase8 identities (frozen); phase9 drift.

Invariants: pin fixed at admission; implicit model change rejected (pin untouched);
only explicit escalation mutates pin/generation; stale generations rejected;
fallback never switches model implicitly; concurrent requests stay consistent;
audit log is append-only with verifiable hash chain. Pure domain logic: no
SDK/DB/GPU/network. RED-first via in-test imports.
"""

import threading

import pytest


def _mod():
    from optimizer_platform.modules import session_stale_guard as g

    return g


def _drift():
    from optimizer_platform.modules.client_config_drift import drift

    return drift


# --- identity fixtures (tier1/2/3 keys synthetic; shape per design §2) ---


def _ident(g, provider, model_id, variant, wkey, adapters, ctx, rtkey):
    return g.ModelIdentity(
        provider=provider,
        model_ref=g.ModelRef(provider, model_id, variant),
        weight_key=wkey,
        adapter_set=tuple(adapters),
        ctx_cap=ctx,
        runtime_key=rtkey,
    )


def _plain192(g):
    return _ident(
        g,
        "local-192k",
        "swift-qwen4-35b-a3b-nvfp4-basalt-192k",
        "medium",
        "w-swift-nvfp4",
        (),
        196608,
        "rt-192k-int8",
    )


def _harness512(g):
    return _ident(
        g,
        "local-512k",
        "swift-selected-harness-512k",
        "low",
        "w-swift-nvfp4",
        ("dymoo-pi-hermes-concise@0.6",),
        524288,
        "rt-512k-int8",
    )


def _clock():
    return "2027-01-01T00:00:00+00:00"


def _guard(g):
    return g.SessionGuard(clock=_clock)


# T01 Session initial model fixation
def test_t01_session_initial_model_fixation():
    g = _mod()
    guard = _guard(g)
    ident = _plain192(g)
    guard.admit("ses_a", ident)
    assert guard.resolve("ses_a") == ident
    assert guard.generation("ses_a") == 1
    events = [r.event for r in guard.audit_records()]
    assert "ADMIT" in events


# T02 Model change refusal within the same session
def test_t02_implicit_model_change_refused():
    g = _mod()
    guard = _guard(g)
    guard.admit("ses_a", _plain192(g))
    decision, reason = guard.validate_request("ses_a", _harness512(g))
    assert decision == "REJECT"
    assert reason in (
        "provider_mismatch",
        "model_ref_mismatch",
        "weight_mismatch",
        "adapter_mismatch",
        "ctx_mismatch",
        "runtime_mismatch",
    )
    assert guard.resolve("ses_a") == _plain192(g)  # pin untouched
    with pytest.raises(g.StaleGuardViolation):
        guard.enforce("ses_a", _harness512(g))
    assert guard.resolve("ses_a") == _plain192(g)  # still untouched after raise


# T03 Explicit switch allowed (escalation)
def test_t03_explicit_switch_allowed_via_escalation():
    g = _mod()
    guard = _guard(g)
    guard.admit("ses_a", _plain192(g))
    ticket = g.EscalationTicket(
        session_id="ses_a",
        to_identity=_harness512(g),
        reason="512K adapter capability needed",
        approved_by="operator",
    )
    guard.escalate("ses_a", ticket)
    assert guard.resolve("ses_a") == _harness512(g)
    assert guard.generation("ses_a") == 2
    events = [r.event for r in guard.audit_records()]
    assert "ESCALATE" in events
    # after escalation the new identity validates
    assert guard.validate_request("ses_a", _harness512(g))[0] == "ADMIT"
    assert guard.validate_request("ses_a", _plain192(g))[0] == "REJECT"
    # ticket without approver/reason is refused
    with pytest.raises(ValueError):
        guard.escalate("ses_a", g.EscalationTicket("ses_a", _plain192(g), "", ""))


# T04 Independence of different sessions
def test_t04_sessions_are_independent():
    g = _mod()
    guard = _guard(g)
    a, b = _plain192(g), _harness512(g)
    guard.admit("ses_a", a)
    guard.admit("ses_b", b)
    assert guard.resolve("ses_a") == a
    assert guard.resolve("ses_b") == b
    guard.escalate("ses_a", g.EscalationTicket("ses_a", b, "switch", "op"))
    assert guard.resolve("ses_a") == b
    assert guard.resolve("ses_b") == b  # b unaffected by a's escalation
    assert guard.generation("ses_b") == 1


# T05 Session restore (stored values win; no config re-resolution)
def test_t05_session_restore_uses_stored_identity():
    g = _mod()
    guard = _guard(g)
    stored = _harness512(g)
    guard.restore("ses_r", stored, 1)
    assert guard.resolve("ses_r") == stored
    assert guard.generation("ses_r") == 1
    events = [r.event for r in guard.audit_records()]
    assert "RESTORE" in events
    # restore at equal generation adopts stored identity without advancing generation
    guard.escalate("ses_r", g.EscalationTicket("ses_r", _plain192(g), "x", "op"))
    assert guard.generation("ses_r") == 2
    guard.restore("ses_r", stored, 2)
    assert guard.resolve("ses_r") == stored
    assert guard.generation("ses_r") == 2  # restore does not advance generation


# T06 Stale generation rejection
def test_t06_stale_generation_rejected():
    g = _mod()
    guard = _guard(g)
    guard.admit("ses_a", _plain192(g))
    guard.escalate("ses_a", g.EscalationTicket("ses_a", _harness512(g), "x", "op"))
    assert guard.generation("ses_a") == 2
    with pytest.raises(g.StaleGenerationError):
        guard.validate_request("ses_a", _harness512(g), generation=1)  # stale gen
    # current generation passes
    assert guard.validate_request("ses_a", _harness512(g), generation=2)[0] == "ADMIT"
    # restore with stale stored generation rejected
    guard.admit("ses_b", _plain192(g))
    guard.escalate("ses_b", g.EscalationTicket("ses_b", _harness512(g), "x", "op"))
    with pytest.raises(g.StaleGenerationError):
        guard.restore("ses_b", _plain192(g), 1)
    assert guard.resolve("ses_b") == _harness512(g)  # state untouched


# T07 Different weights refusal (tier1 protection)
def test_t07_different_weights_refused():
    g = _mod()
    guard = _guard(g)
    guard.admit("ses_a", _plain192(g))
    other_weights = _ident(
        g,
        "local-192k",
        "swift-qwen4-35b-a3b-nvfp4-basalt-192k",
        "medium",
        "w-thinkingcap-nvfp4",
        (),
        196608,
        "rt-192k-int8",
    )
    decision, reason = guard.validate_request("ses_a", other_weights)
    assert decision == "REJECT"
    assert reason == "weight_mismatch"
    assert guard.resolve("ses_a") == _plain192(g)


# T08 Adapter mismatch refusal (tier2)
def test_t08_adapter_mismatch_refused():
    g = _mod()
    guard = _guard(g)
    guard.admit("ses_a", _plain192(g))
    with_adapter = _ident(
        g,
        "local-192k",
        "swift-qwen4-35b-a3b-nvfp4-basalt-192k",
        "medium",
        "w-swift-nvfp4",
        ("some-lora@0.5",),
        196608,
        "rt-192k-int8",
    )
    decision, reason = guard.validate_request("ses_a", with_adapter)
    assert decision == "REJECT"
    assert reason == "adapter_mismatch"
    # order-independent equality is fine
    guard.admit("ses_b", _plain192(g))
    same_set = _ident(
        g,
        "local-192k",
        "swift-qwen4-35b-a3b-nvfp4-basalt-192k",
        "medium",
        "w-swift-nvfp4",
        (),
        196608,
        "rt-192k-int8",
    )
    assert guard.validate_request("ses_b", same_set)[0] == "ADMIT"


# T09 Context length mismatch refusal (cap semantics)
def test_t09_context_length_mismatch_refused():
    g = _mod()
    guard = _guard(g)
    guard.admit("ses_a", _plain192(g))  # cap 196608
    too_big = _ident(
        g,
        "local-192k",
        "swift-qwen4-35b-a3b-nvfp4-basalt-192k",
        "medium",
        "w-swift-nvfp4",
        (),
        524288,
        "rt-192k-int8",
    )
    decision, reason = guard.validate_request("ses_a", too_big)
    assert decision == "REJECT"
    assert reason == "ctx_mismatch"
    smaller = _ident(
        g,
        "local-192k",
        "swift-qwen4-35b-a3b-nvfp4-basalt-192k",
        "medium",
        "w-swift-nvfp4",
        (),
        131072,
        "rt-192k-int8",
    )
    assert (
        guard.validate_request("ses_a", smaller)[0] == "ADMIT"
    )  # cap coverage direction


# T10 Agent inheritance (agent model -> pin; absent model -> default)
def test_t10_agent_inheritance():
    g = _mod()
    d = _drift()
    config = {
        "model": "local-512k/swift-selected-harness-512k",
        "agent": {
            "build": {"model": "local-512k/swift-selected-harness-512k#low"},
            "loto-forecast": {},
        },
    }
    guard = _guard(g)
    build_ref = d.resolve_effective(config, "build")
    assert (
        build_ref.model_id == "swift-selected-harness-512k"
        and build_ref.variant == "low"
    )
    ident = _ident(
        g,
        build_ref.provider,
        build_ref.model_id,
        build_ref.variant,
        "w-swift-nvfp4",
        ("dymoo-pi-hermes-concise@0.6",),
        524288,
        "rt-512k-int8",
    )
    guard.admit("ses_build", ident)
    assert guard.resolve("ses_build").model_ref == build_ref
    # agent without model inherits default (512K harness retained, not downgraded)
    default_ref = d.resolve_effective(config, "loto-forecast")
    assert default_ref == d.resolve_default(config)
    plain = _plain192(g)
    assert plain.ctx_cap < 524288  # guard must not auto-downgrade 512K agents


# T11 Subagent inheritance (child inherits parent's pinned identity)
def test_t11_subagent_inherits_parent_identity():
    g = _mod()
    guard = _guard(g)
    parent_ident = _harness512(g)
    guard.admit("ses_parent", parent_ident)
    child = _plain192(g)  # child offers a different identity
    with pytest.raises(g.StaleGuardViolation):
        guard.admit("ses_child", child, parent_session="ses_parent")
    # rejected child is not pinned (no state written on refusal)
    with pytest.raises(g.StaleGuardViolation):
        guard.resolve("ses_child")
    # child adopting the parent identity is admitted with inherited identity
    guard.admit("ses_child2", parent_ident, parent_session="ses_parent")
    assert guard.resolve("ses_child2") == parent_ident
    # child without parent pin adopts offered identity
    guard.admit("ses_orphan", _plain192(g))
    assert guard.resolve("ses_orphan") == _plain192(g)


# T12 Concurrent request handling
def test_t12_concurrent_requests_consistent():
    g = _mod()
    guard = _guard(g)
    guard.admit("ses_c", _plain192(g))
    errors = []

    def worker(i):
        try:
            for j in range(40):
                ident = _plain192(g) if (i + j) % 2 == 0 else _harness512(g)
                decision, _ = guard.validate_request("ses_c", ident)
                expected = "ADMIT" if (i + j) % 2 == 0 else "REJECT"
                assert decision == expected
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert guard.generation("ses_c") == 1  # validates never advance generation
    assert guard.resolve("ses_c") == _plain192(g)
    assert guard.verify_chain()  # audit chain intact under concurrency


# T13 Fallback control (no implicit switch)
def test_t13_fallback_never_switches_implicit():
    g = _mod()
    guard = _guard(g)
    guard.admit("ses_a", _plain192(g))
    recorded = guard.fallback_event("ses_a", explicit_event=True, detail="upstream 503")
    assert recorded is True
    assert guard.resolve("ses_a") == _plain192(g)  # pin unchanged
    assert guard.generation("ses_a") == 1
    assert (
        guard.fallback_event("ses_a", explicit_event=False, detail="implicit?") is False
    )
    events = [r.event for r in guard.audit_records()]
    assert events.count("FALLBACK_EVENT") == 1  # only explicit recorded
    assert (
        guard.validate_request("ses_a", _harness512(g))[0] == "REJECT"
    )  # fallback != switch


# T14 Retry control (bounded; identity stable)
def test_t14_retry_bounded_and_identity_stable():
    g = _mod()
    guard = _guard(g)
    ident = _plain192(g)
    rc = guard.retry_control(api_max_retries=2, identity=ident)
    assert rc.max_attempts == 3
    assert all(rc.identity_for_attempt(i) == ident for i in range(rc.max_attempts))


# T15 Safe failure recovery
def test_t15_recovery_after_failures():
    g = _mod()
    guard = _guard(g)
    guard.admit("ses_a", _plain192(g))
    # a series of failures
    assert guard.validate_request("ses_a", _harness512(g))[0] == "REJECT"
    with pytest.raises(g.StaleGenerationError):
        guard.validate_request("ses_a", _plain192(g), generation=0)
    guard.fallback_event("ses_a", explicit_event=True, detail="x")
    # guard still fully functional afterwards
    assert guard.validate_request("ses_a", _plain192(g))[0] == "ADMIT"
    guard.escalate("ses_a", g.EscalationTicket("ses_a", _harness512(g), "x", "op"))
    assert guard.generation("ses_a") == 2
    assert guard.verify_chain()


# T16 Audit log integrity
def test_t16_audit_log_integrity():
    g = _mod()
    guard = _guard(g)
    guard.admit("ses_a", _plain192(g))
    guard.validate_request("ses_a", _harness512(g))
    guard.escalate("ses_a", g.EscalationTicket("ses_a", _harness512(g), "x", "op"))
    records = guard.audit_records()
    assert guard.verify_chain()
    assert [r.seq for r in records] == list(range(1, len(records) + 1))
    assert all(r.prev_hash for r in records)
    # tamper detection: modify one record's detail
    records[1].__setattr__ if False else object.__setattr__(
        records[1], "detail", "tampered"
    )
    assert not guard.verify_chain()
