"""Campaign v4 §6: Thinking client request control — TC01–TC10.

Legitimacy rule: only explicitly-attributed background requests may be
suppressed/deferred; foreground/unknown requests are always admitted
(fail-open: never guess, never drop a legitimate request).
"""

import pytest

from optimizer_platform.modules.thinking_request_control import (
    DecisionKind,
    PinnedIdentity,
    RequestControl,
    RequestRecord,
)


def _rec(rid: str, origin: str = "foreground", model: str = "m1", ctx: int = 0, fp: str = "") -> RequestRecord:
    return RequestRecord(
        request_id=rid,
        session_id="ses_a",
        agent_id="agent_main",
        model_id=model,
        origin=origin,
        context_length_required=ctx,
        payload_fingerprint=fp,
    )


def _control(pin: PinnedIdentity | None = None) -> RequestControl:
    return RequestControl(
        pin_provider=lambda _sid: pin,
        authorization_validator=lambda *_args: True,
    )


def test_tc01_background_duplicate_suppressed():
    c = _control()
    d1 = c.submit(_rec("r1", origin="background", fp="f1"))
    d2 = c.submit(_rec("r2", origin="background", fp="f1"))
    assert d1.kind is DecisionKind.ADMITTED
    assert d2.kind is DecisionKind.SUPPRESSED_DUPLICATE
    assert d2.coalesced_into == "r1"
    assert c.run_admitted() == 1  # duplicate never executes separately


def test_tc02_foreground_never_suppressed():
    c = _control()
    d1 = c.submit(_rec("r1", origin="foreground", fp="f1"))
    d2 = c.submit(_rec("r2", origin="foreground", fp="f1"))
    assert d1.kind is DecisionKind.ADMITTED
    assert d2.kind is DecisionKind.ADMITTED
    assert c.run_admitted() == 2


def test_tc03_concurrent_identical_background_coalesced_single_flight():
    c = _control()
    c.submit(_rec("r1", origin="background", fp="f1"))
    c.begin("r1")  # r1 now in flight
    d2 = c.submit(_rec("r2", origin="background", fp="f1"))
    assert d2.kind is DecisionKind.COALESCED
    assert d2.coalesced_into == "r1"
    assert c.run_admitted() == 1  # single-flight: the in-flight request serves both


def test_tc04_legitimate_512k_request_retained():
    pin = PinnedIdentity(model_id="harness-512k", context_length=524288)
    c = _control(pin)
    d = c.submit(_rec("r1", origin="background", model="harness-512k", ctx=524288))
    assert d.kind is DecisionKind.ADMITTED  # matches pin: needed request kept
    assert c.run_admitted() == 1


def test_tc05_unneeded_background_512k_deferred_not_dropped():
    pin = PinnedIdentity(model_id="plain-192k", context_length=196608)
    c = _control(pin)
    d = c.submit(_rec("r1", origin="background", model="harness-512k", ctx=524288))
    assert d.kind is DecisionKind.DEFERRED_UNAUTHORIZED
    assert d.reason  # explicit reason recorded
    # deferred is re-drivable, not destroyed
    assert c.requeue_deferred("ses_a") == []  # no authorization yet
    assert c.run_admitted() == 0
    assert len(c.deferred_ids()) == 1


def test_tc06_switch_authorization_then_requeue_admits():
    pin = PinnedIdentity(model_id="plain-192k", context_length=196608)
    c = _control(pin)
    c.submit(_rec("r1", origin="background", model="harness-512k", ctx=524288))
    with pytest.raises(ValueError):
        c.authorize_switch("ses_a", "harness-512k", approved_by="", reason="")
    c.authorize_switch("ses_a", "harness-512k", approved_by="operator", reason="batch job")
    admitted = c.requeue_deferred("ses_a")
    assert [d.request_id for d in admitted] == ["r1"]
    assert admitted[0].kind is DecisionKind.ADMITTED
    assert c.run_admitted() == 1


def test_switch_authorization_is_single_use():
    pin = PinnedIdentity(model_id="plain-192k", context_length=196608)
    c = _control(pin)
    c.submit(_rec("r1", origin="background", model="harness-512k", ctx=524288))
    c.authorize_switch("ses_a", "harness-512k", approved_by="operator", reason="batch job")
    assert len(c.requeue_deferred("ses_a")) == 1
    assert c.run_admitted() == 1
    second = c.submit(_rec("r2", origin="background", model="harness-512k", ctx=524288))
    assert second.kind is DecisionKind.DEFERRED_UNAUTHORIZED


def test_switch_authorization_expires():
    pin = PinnedIdentity(model_id="plain-192k", context_length=196608)
    clock = [0.0]
    c = RequestControl(
        pin_provider=lambda _sid: pin,
        authorization_validator=lambda *_args: True,
        clock=lambda: clock[0],
    )
    c.submit(_rec("r1", origin="background", model="harness-512k", ctx=524288))
    c.authorize_switch("ses_a", "harness-512k", approved_by="operator", reason="batch", ttl_s=5)
    clock[0] = 6.0
    assert c.requeue_deferred("ses_a") == []


def test_switch_authorization_requires_authenticated_issuer():
    c = RequestControl(
        pin_provider=lambda _sid: PinnedIdentity("plain-192k", 196608),
        authorization_validator=lambda *_args: False,
    )
    with pytest.raises(PermissionError):
        c.authorize_switch("ses_a", "harness-512k", "operator", "reason")


def test_tc07_unknown_origin_fail_open_admitted():
    c = _control(PinnedIdentity(model_id="plain-192k", context_length=196608))
    d = c.submit(_rec("r1", origin="unknown", model="harness-512k", ctx=524288))
    assert d.kind is DecisionKind.ADMITTED  # attribution absent: never suppress by guessing


def test_tc08_cancel_and_timeout_path():
    c = _control()
    c.submit(_rec("r1"))
    assert c.cancel("r1") is True
    assert c.cancel("r1") is False  # already terminal
    assert c.run_admitted() == 0
    assert c.wait_for("r1", timeout=0.0) == "canceled"


def test_tc09_retry_bounded_identity_stable():
    c = _control()
    calls = {"n": 0}

    def flaky(_rec: RequestRecord) -> bool:
        calls["n"] += 1
        return calls["n"] >= 3  # fails twice, succeeds on 3rd

    attempts, decision = c.submit_with_retry(_rec("r1", model="m1"), max_attempts=3, attempt_hook=flaky)
    assert attempts == 3
    assert decision.kind is DecisionKind.ADMITTED
    # identity (model_id) stable across attempts
    assert all(r.model_id == "m1" for r in c.records())


def test_tc10_records_carry_no_secret_fields():
    with pytest.raises(TypeError):
        RequestRecord(
            request_id="r1",
            session_id="ses_a",
            agent_id="agent_main",
            model_id="m1",
            origin="foreground",
            context_length_required=0,
            payload_fingerprint="",
            api_key="sk-should-not-exist",  # type: ignore[call-arg]
        )
    c = _control()
    c.submit(_rec("r1"))
    forbidden = {"api_key", "token", "secret", "password"}
    for r in c.records():
        assert not (forbidden & set(r.__dict__.keys()))
        assert "sk-" not in str(r.__dict__.values())
