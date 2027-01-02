"""Campaign v5 §11: integrated CPU failure-injection scenarios.

Wires the real campaign modules together (session_stale_guard,
thinking_request_control, runtime_readiness_integration,
independent_control_plane) and injects one fault per named scenario.
Every scenario is pure CPU logic with injected fakes — no GPU, no
production connection.
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from optimizer_platform.modules.independent_control_plane import (
    AuditLog,
    Checkpoint,
    FakeProcessTable,
    HealthMonitor,
    LeaseObserver,
    ProcessIdentity,
    RecoveryPlanner,
    RuntimeProber,
    TransitionOrchestrator,
    Watchdog,
)
from optimizer_platform.modules.runtime_readiness_integration import (
    ReadinessEvent,
    ReadinessGate,
)
from optimizer_platform.modules.session_stale_guard import (
    ModelIdentity,
    ModelRef,
    SessionGuard,
    StaleGuardViolation,
)
from optimizer_platform.modules.thinking_request_control import (
    DecisionKind,
    RequestControl,
    RequestRecord,
)

__all__ = ["SCENARIOS", "ScenarioResult", "run_all", "run_scenario"]


@dataclass(frozen=True)
class ScenarioResult:
    scenario: str
    outcome: str
    passed: bool
    detail: str = ""


class Clock:
    def __init__(self) -> None:
        self.t = 1000

    def __call__(self) -> int:
        self.t += 1
        return self.t


def _ident(model_id: str) -> ModelIdentity:
    return ModelIdentity(
        provider="local",
        model_ref=ModelRef("local", model_id, None),
        weight_key="w0",
        adapter_set=(),
        ctx_cap=196608,
        runtime_key="rt1",
    )


def _record(
    session_id: str, model_id: str, origin: str, fp: str, rid: str
) -> RequestRecord:
    return RequestRecord(
        request_id=rid,
        session_id=session_id,
        agent_id="agent",
        model_id=model_id,
        origin=origin,
        context_length_required=196608,
        payload_fingerprint=fp,
    )


def _control() -> RequestControl:
    return RequestControl(pin_provider=lambda _sid: None)


def _orchestrator() -> tuple[TransitionOrchestrator, AuditLog]:
    clock = Clock()
    log = AuditLog(clock=clock)
    return TransitionOrchestrator(clock=clock, audit=log), log


def _s_control_plane_down() -> ScenarioResult:
    wd = Watchdog(clock=Clock(), heartbeat_budget_s=5)
    wd.beat()
    outcome = wd.tick(elapsed_s=99)  # supervisor silent far beyond budget
    return ScenarioResult("control_plane_down", outcome, outcome == "stale")


def _s_router_down() -> ScenarioResult:
    hm = HealthMonitor(probe=lambda _svc: False, clock=Clock())
    outcome = "unhealthy" if hm.check("router") is False else "ok"
    return ScenarioResult("router_down", outcome, outcome == "unhealthy")


def _s_basalt_down() -> ScenarioResult:
    table = FakeProcessTable([ProcessIdentity(pid=50, start_ticks=10, comm="other")])
    found = RuntimeProber(table=table, clock=Clock()).discover("basalt")
    outcome = "absent" if found == [] else "present"
    return ScenarioResult("basalt_down", outcome, outcome == "absent")


def _s_pid_reuse() -> ScenarioResult:
    table = FakeProcessTable(
        [ProcessIdentity(pid=111, start_ticks=9999, comm="basalt")]
    )
    recorded = ProcessIdentity(pid=111, start_ticks=5000, comm="basalt")
    current = table.scan()[0]
    ok = RuntimeProber.validate_identity(current, recorded.start_ticks)
    outcome = "identity_mismatch" if not ok else "accepted"
    return ScenarioResult("pid_reuse", outcome, outcome == "identity_mismatch")


def _s_stale_lease() -> ScenarioResult:
    table = FakeProcessTable([ProcessIdentity(pid=777, start_ticks=1, comm="basalt")])
    locks = {
        "gpu_x.lock": {"pid": 999, "start_ticks": 1, "resource": "gpu:0"}
    }  # holder gone
    obs = LeaseObserver(table=table, read_lock=locks.get)
    o = obs.observe("gpu_x.lock")
    outcome = "stale" if o.stale else "live"
    return ScenarioResult(
        "stale_lease", outcome, outcome == "stale" and o.holder_pid == 999
    )


def _s_readiness_failure() -> ScenarioResult:
    gate = ReadinessGate(clock=Clock())
    can = gate.can_serve("model-x", 1)  # no load ever completed
    outcome = "not_ready" if can is False else "served_early"
    return ScenarioResult("readiness_failure", outcome, outcome == "not_ready")


def _s_generation_mismatch() -> ScenarioResult:
    gate = ReadinessGate(clock=Clock())
    gate.record(
        ReadinessEvent(model_id="m", generation=1, lease_holder="pid-x", ready=True)
    )
    ok = gate.is_ready("m", 2, "pid-x")  # stale generation
    outcome = "stale_generation" if ok is False else "accepted"
    return ScenarioResult("generation_mismatch", outcome, outcome == "stale_generation")


def _s_session_competition() -> ScenarioResult:
    guard = SessionGuard()
    guard.admit("ses_a", _ident("model-192k"))
    guard.admit("ses_b", _ident("model-512k"))
    isolated = guard.resolve("ses_a").model_ref.model_id == "model-192k" and (
        guard.resolve("ses_b").model_ref.model_id == "model-512k"
    )
    re_admit_rejected = False
    try:
        guard.admit("ses_a", _ident("other"))
    except ValueError:
        re_admit_rejected = True
    passed = isolated and re_admit_rejected
    return ScenarioResult(
        "session_competition", "isolated" if passed else "leaked", passed
    )


def _s_agent_subagent_competition() -> ScenarioResult:
    guard = SessionGuard()
    guard.admit("parent", _ident("model-192k"))
    violation = False
    try:
        guard.admit("child", _ident("model-512k"), parent_session="parent")
    except StaleGuardViolation:
        violation = True
    guard.admit("child_ok", _ident("model-192k"), parent_session="parent")
    passed = violation and guard.resolve("child_ok").model_ref.model_id == "model-192k"
    return ScenarioResult(
        "agent_subagent_competition",
        "child_violation" if passed else "uncovered",
        passed,
    )


def _s_duplicate_request() -> ScenarioResult:
    control = _control()
    d1 = control.submit(_record("ses_1", "m", "background", "fp-1", "r1"))
    d2 = control.submit(_record("ses_1", "m", "background", "fp-1", "r2"))
    passed = (
        d1.kind is DecisionKind.ADMITTED
        and d2.kind is DecisionKind.SUPPRESSED_DUPLICATE
    )
    return ScenarioResult(
        "duplicate_request", "suppressed" if passed else "not_suppressed", passed
    )


def _s_background_foreground() -> ScenarioResult:
    control = _control()
    d1 = control.submit(_record("ses_1", "m", "foreground", "fp-1", "r1"))
    d2 = control.submit(_record("ses_1", "m", "foreground", "fp-1", "r2"))
    passed = d1.kind is DecisionKind.ADMITTED and d2.kind is DecisionKind.ADMITTED
    return ScenarioResult(
        "background_request", "fail_open" if passed else "suppressed", passed
    )


def _s_timeout() -> ScenarioResult:
    orch, _log = _orchestrator()
    order: list[str] = []

    def slow():
        raise TimeoutError("step exceeded")

    ok = orch.run(
        name="inj-timeout",
        steps=[lambda: order.append("s1"), slow],
        rollbacks=[lambda: order.append("r1"), lambda: order.append("r2")],
        timeout_s=1,
        retry_budget=0,
        sleeper=lambda _s: None,
    )
    passed = ok is False and order == ["s1", "r2", "r1"]
    return ScenarioResult(
        "timeout", "rolled_back" if passed else "not_rolled_back", passed
    )


def _s_retry() -> ScenarioResult:
    orch, _log = _orchestrator()
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("transient")

    ok = orch.run(
        name="inj-retry",
        steps=[flaky],
        rollbacks=[lambda: None],
        timeout_s=5,
        retry_budget=3,
        sleeper=lambda _s: None,
    )
    passed = ok is True and calls["n"] == 3
    return ScenarioResult("retry", "recovered" if passed else "not_recovered", passed)


def _s_rollback() -> ScenarioResult:
    orch, _log = _orchestrator()
    order: list[str] = []

    def always_fail():
        raise RuntimeError("permanent")

    ok = orch.run(
        name="inj-rollback",
        steps=[lambda: order.append("s1"), always_fail],
        rollbacks=[lambda: order.append("r1"), lambda: order.append("r2")],
        timeout_s=5,
        retry_budget=1,
        sleeper=lambda _s: None,
    )
    passed = ok is False and order == ["s1", "r2", "r1"]
    return ScenarioResult(
        "rollback", "rolled_back" if passed else "not_rolled_back", passed
    )


def _s_process_recovery() -> ScenarioResult:
    gate = ReadinessGate(clock=Clock())
    gate.record(
        ReadinessEvent(model_id="old", generation=1, lease_holder="pid-old", ready=True)
    )
    planner = RecoveryPlanner(gate=gate, clock=Clock())
    plan = planner.plan_recovery(
        lost_model_id="new",
        previous_pin="old",
        previous_generation=1,
        lease_holder="pid-old",
    )
    plan_bad = planner.plan_recovery(
        lost_model_id="new",
        previous_pin="old",
        previous_generation=1,
        lease_holder="pid-OTHER",
    )
    passed = (
        plan.restorable
        and (not plan_bad.restorable)
        and "lease" in plan_bad.escalate_reason
    )
    return ScenarioResult(
        "process_recovery", "restorable" if passed else "not_restorable", passed
    )


def _s_checkpoint_restore() -> ScenarioResult:
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "cp.json"
        Checkpoint(path=path, clock=Clock()).save(
            state={"phase": "mid", "generation": 7, "task": "inject"}
        )
        restored = Checkpoint(path=path, clock=Clock()).load()
    passed = restored["state"] == {"phase": "mid", "generation": 7, "task": "inject"}
    return ScenarioResult(
        "checkpoint_restore", "restored" if passed else "lost", passed
    )


_SCENARIO_FUNCS: dict[str, Callable[[], ScenarioResult]] = {
    "control_plane_down": _s_control_plane_down,
    "router_down": _s_router_down,
    "basalt_down": _s_basalt_down,
    "pid_reuse": _s_pid_reuse,
    "stale_lease": _s_stale_lease,
    "readiness_failure": _s_readiness_failure,
    "generation_mismatch": _s_generation_mismatch,
    "session_competition": _s_session_competition,
    "agent_subagent_competition": _s_agent_subagent_competition,
    "duplicate_request": _s_duplicate_request,
    "background_request": _s_background_foreground,
    "timeout": _s_timeout,
    "retry": _s_retry,
    "rollback": _s_rollback,
    "process_recovery": _s_process_recovery,
    "checkpoint_restore": _s_checkpoint_restore,
}

SCENARIOS: tuple[str, ...] = tuple(_SCENARIO_FUNCS.keys())


def run_scenario(name: str) -> ScenarioResult:
    return _SCENARIO_FUNCS[name]()


def run_all() -> dict[str, ScenarioResult]:
    return {name: run_scenario(name) for name in SCENARIOS}
