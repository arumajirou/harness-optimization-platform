"""Campaign v4 §9/§10: Readiness/generation binding, failure recovery,
observability — R1–R8."""

import pytest

from optimizer_platform.modules.runtime_readiness_integration import (
    FailureRecovery,
    ObsLog,
    ReadinessEvent,
    ReadinessGate,
    RecoveryOutcome,
)


class Clock:
    def __init__(self) -> None:
        self.t = 0

    def __call__(self) -> int:
        self.t += 1
        return self.t


def test_r01_readiness_bound_to_model_id():
    g = ReadinessGate(clock=Clock())
    g.record(ReadinessEvent(model_id="model-a", generation=1, lease_holder="pid1", ready=True))
    assert g.is_ready("model-a", 1, "pid1") is True
    # health of a DIFFERENT model never counts
    assert g.is_ready("model-b", 1, "pid1") is False
    g.record(ReadinessEvent(model_id="model-b", generation=1, lease_holder="pid1", ready=True))
    assert g.is_ready("model-a", 1, "pid1") is True  # a's readiness unaffected


def test_r02_readiness_bound_to_generation():
    g = ReadinessGate(clock=Clock())
    g.record(ReadinessEvent(model_id="m", generation=1, lease_holder="p", ready=True))
    assert g.is_ready("m", 1, "p") is True
    assert g.is_ready("m", 2, "p") is False  # stale generation
    g.record(ReadinessEvent(model_id="m", generation=2, lease_holder="p", ready=True))
    assert g.is_ready("m", 1, "p") is False  # old gen does not resurrect
    assert g.is_ready("m", 2, "p") is True


def test_r03_new_model_id_not_permitted_before_load_completion():
    g = ReadinessGate(clock=Clock())
    g.record(ReadinessEvent(model_id="old", generation=1, lease_holder="p", ready=True))
    # "new" has no ready event at all: load not completed
    assert g.can_serve("new", 1) is False
    g.record(ReadinessEvent(model_id="new", generation=1, lease_holder="p", ready=False))
    assert g.can_serve("new", 1) is False  # load started, not completed
    g.record(ReadinessEvent(model_id="new", generation=1, lease_holder="p", ready=True))
    assert g.can_serve("new", 1) is True


def test_r04_failure_recovery_revalidates_old_model_and_lease():
    g = ReadinessGate(clock=Clock())
    g.record(ReadinessEvent(model_id="old-model", generation=1, lease_holder="pid-old", ready=True))
    fr = FailureRecovery(gate=g, clock=Clock())
    result = fr.on_failure(
        session_id="ses_a",
        previous_pin="old-model",
        previous_generation=1,
        failed_model_id="new-model",
        current_lease_holder="pid-old",
    )
    assert result.outcome is RecoveryOutcome.RESTORED
    assert result.attempts_used >= 1
    assert g.is_ready("old-model", 1, "pid-old") is True


def test_r05_lease_holder_mismatch_escalates_no_auto_switch():
    g = ReadinessGate(clock=Clock())
    g.record(ReadinessEvent(model_id="old-model", generation=1, lease_holder="pid-old", ready=True))
    fr = FailureRecovery(gate=g, clock=Clock())
    result = fr.on_failure(
        session_id="ses_a",
        previous_pin="old-model",
        previous_generation=1,
        failed_model_id="new-model",
        current_lease_holder="pid-OTHER",  # lease authority changed
    )
    assert result.outcome is RecoveryOutcome.ESCALATED
    assert "lease" in result.reason.lower()


def test_r06_recovery_retry_bounded():
    g = ReadinessGate(clock=Clock())
    # old model never becomes ready -> bounded attempts, then escalate
    fr = FailureRecovery(gate=g, clock=Clock(), max_recovery_attempts=3)
    result = fr.on_failure(
        session_id="ses_a",
        previous_pin="old-model",
        previous_generation=1,
        failed_model_id="new-model",
        current_lease_holder="pid-old",
    )
    assert result.outcome is RecoveryOutcome.ESCALATED
    assert result.attempts_used == 3


def test_r07_obs_log_complete_and_monotonic():
    log = ObsLog(clock=Clock())
    log.record(session_id="s1", agent_id="a1", model_id="m1", generation=1, event="load_start")
    log.record(session_id="s1", agent_id="a1", model_id="m1", generation=1, event="load_end")
    entries = log.entries()
    assert len(entries) == 2
    assert entries[0]["ts"] < entries[1]["ts"]  # monotonic
    required = {"ts", "session_id", "agent_id", "model_id", "generation", "event"}
    assert required <= set(entries[0].keys())


def test_r08_obs_log_rejects_secret_like_values():
    log = ObsLog(clock=Clock())
    with pytest.raises(ValueError):
        log.record(session_id="s1", model_id="m1", generation=1, event="e", api_key="sk-live-abc")
    with pytest.raises(ValueError):
        log.record(session_id="s1", model_id="m1", generation=1, event="e", token="abc")
    with pytest.raises(ValueError):
        log.record(session_id="s1", model_id="m1", generation=1, event="e", note="Bearer xyz123")
    assert log.entries() == []  # nothing secret-like was stored
