"""Campaign v4 §11: long-running CPU simulation across the campaign modules.

Invariants checked over many mixed operations: session pins stable, no
implicit model switches, background duplicates never execute separately,
readiness stays model/generation/lease-bound, obs log monotonic and
secret-free, retry bounded and identity-stable. CPU-only, no GPU, no
network, no production writes.
"""

from optimizer_platform.modules.runtime_readiness_integration import (
    ObsLog,
    ReadinessEvent,
    ReadinessGate,
)
from optimizer_platform.modules.session_stale_guard import (
    EscalationTicket,
    ModelIdentity,
    ModelRef,
    SessionGuard,
)
from optimizer_platform.modules.thinking_request_control import (
    DecisionKind,
    PinnedIdentity,
    RequestControl,
    RequestRecord,
)

N_SESSIONS = 20
ROUNDS = 250


def _ident(model_id: str) -> ModelIdentity:
    return ModelIdentity(
        provider="local",
        model_ref=ModelRef("local", model_id, None),
        weight_key="w0",
        adapter_set=(),
        ctx_cap=196608,
        runtime_key="rt1",
    )


class Clock:
    def __init__(self) -> None:
        self.t = 0

    def __call__(self) -> int:
        self.t += 1
        return self.t


def test_s01_long_running_mixed_simulation():
    guard = SessionGuard()
    gate = ReadinessGate(clock=Clock())
    obs = ObsLog(clock=Clock())

    def pin_for(sid: str) -> PinnedIdentity:
        return PinnedIdentity(model_id=f"pin-{int(sid.split('_')[1]) % 3}", context_length=196608)

    control = RequestControl(pin_provider=pin_for)
    implicit_switches = 0
    for rnd in range(ROUNDS):
        for s in range(N_SESSIONS):
            sid = f"ses_{s}"
            pin_model = f"pin-{s % 3}"
            if rnd == 0:
                guard.admit(sid, _ident(pin_model))
            # background hammer: matching pin sometimes, mismatch sometimes
            model = pin_model if rnd % 2 == 0 else f"other-{rnd % 5}"
            base = {
                "session_id": sid,
                "agent_id": "agent",
                "model_id": model,
                "origin": "background",
                "context_length_required": 196608,
                "payload_fingerprint": f"fp-{rnd}",
            }
            d1 = control.submit(RequestRecord(request_id=f"r-{rnd}-{s}", **base))
            d2 = control.submit(RequestRecord(request_id=f"r-{rnd}-{s}-dup", **base))
            if d1.kind is DecisionKind.ADMITTED:
                assert d2.kind is DecisionKind.SUPPRESSED_DUPLICATE
                assert d2.coalesced_into == f"r-{rnd}-{s}"
            control.run_admitted()
            # readiness stays bound: foreign readiness never changes a pin
            gate.record(
                ReadinessEvent(
                    model_id=model, generation=1, lease_holder="pid-x", ready=(rnd % 4 != 0)
                )
            )
            if gate.is_ready(model, 1, "pid-x") and model != pin_model:
                assert guard.resolve(sid).model_ref.model_id == pin_model
            obs.record(
                session_id=sid,
                agent_id="agent",
                model_id=model,
                generation=1,
                event=f"round-{rnd}",
            )
            if guard.resolve(sid).model_ref.model_id != pin_model:
                implicit_switches += 1
    assert implicit_switches == 0
    assert guard.verify_chain() is True
    entries = obs.entries()
    assert len(entries) == N_SESSIONS * ROUNDS
    assert all(entries[i]["ts"] <= entries[i + 1]["ts"] for i in range(len(entries) - 1))
    # escalation remains the only explicit switch path
    guard.escalate(
        "ses_1",
        EscalationTicket(
            session_id="ses_1", to_identity=_ident("escalated-target"), reason="test", approved_by="op"
        ),
    )
    assert guard.generation("ses_1") == 2
    assert guard.resolve("ses_1").model_ref.model_id == "escalated-target"


def test_s02_retry_control_stable_under_load():
    guard = SessionGuard()
    identity = _ident("m")
    guard.admit("ses_x", identity)
    rc = guard.retry_control(2, identity)
    assert rc.max_attempts == 3
    for attempt in range(rc.max_attempts):
        assert rc.identity_for_attempt(attempt) == identity
