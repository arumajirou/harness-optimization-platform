"""Campaign v5 §2/§11: Independent CPU Control Plane — CP01–CP16.

GPU-independence: every test runs with an injected fake process table and
injected predicates; no module in the control plane shell may invoke GPU
tooling (nvidia-smi) or require a live runtime.
"""

import json

from optimizer_platform.modules.independent_control_plane import (
    AuditLog,
    Checkpoint,
    FakeProcessTable,
    HealthMonitor,
    LeaseObserver,
    ManifestValidator,
    ProcessIdentity,
    RecoveryPlanner,
    RuntimeProber,
    TransitionOrchestrator,
    Watchdog,
    WindowConfig,
    WindowDetector,
)


class Clock:
    def __init__(self) -> None:
        self.t = 1000

    def __call__(self) -> int:
        self.t += 1
        return self.t


def _proc(pid: int, ticks: int, comm: str = "basalt") -> ProcessIdentity:
    return ProcessIdentity(pid=pid, start_ticks=ticks, comm=comm)


def test_cp01_process_discovery_and_identity_validation():
    table = FakeProcessTable([_proc(111, 5000), _proc(222, 6000, "llama-swap")])
    prober = RuntimeProber(table=table, clock=Clock())
    found = prober.discover("basalt")
    assert [p.pid for p in found] == [111]
    # identity validation: recorded start_ticks must match (PID reuse guard)
    assert prober.validate_identity(_proc(111, 5000), 5000) is True
    assert prober.validate_identity(_proc(111, 9999), 5000) is False


def test_cp02_pid_reuse_protection():
    table = FakeProcessTable([_proc(111, 9999)])  # pid 111 reused with new start_ticks
    prober = RuntimeProber(table=table, clock=Clock())
    recorded = _proc(111, 5000)
    current = table.scan()
    match = [p for p in current if p.pid == recorded.pid]
    assert match and prober.validate_identity(match[0], recorded.start_ticks) is False
    assert (
        prober.discover("basalt")[0].start_ticks == 9999
    )  # discovery sees the new process


def test_cp03_health_monitoring_injected():
    state = {"up": True}
    hm = HealthMonitor(probe=lambda _svc: state["up"], clock=Clock())
    assert hm.check("router") is True
    state["up"] = False
    assert hm.check("router") is False


def test_cp04_lease_observation_stale_holder():
    table = FakeProcessTable([_proc(111, 5000)])
    locks = {
        "gpu_0.lock": {"pid": 111, "start_ticks": 5000, "resource": "gpu:0"},
        "gpu_1.lock": {
            "pid": 999,
            "start_ticks": 1,
            "resource": "gpu:1",
        },  # holder gone
    }
    obs = LeaseObserver(table=table, read_lock=lambda name: locks.get(name))
    assert obs.observe("gpu_0.lock").stale is False
    stale = obs.observe("gpu_1.lock")
    assert stale.stale is True
    assert stale.holder_pid == 999


def test_cp05_manifest_validation(tmp_path):
    manifest = tmp_path / "m.json"
    manifest.write_text(json.dumps({"version": 1, "steps": ["a"], "rollback": ["b"]}))
    import hashlib

    sha = hashlib.sha256(manifest.read_bytes()).hexdigest()
    mv = ManifestValidator(clock=Clock())
    assert mv.validate_sha(str(manifest), sha) is True
    assert mv.validate_sha(str(manifest), "0" * 64) is False
    assert mv.validate_schema({"version": 1, "steps": [], "rollback": []}) is True
    assert mv.validate_schema({"version": 1, "steps": []}) is False  # rollback missing


def test_cp06_window_all_conditions_or_postpone():
    conds = {k: True for k in WindowConfig.condition_names()}
    wd = WindowDetector(conditions=conds, config=WindowConfig(max_wait_s=3600))
    assert wd.window_open() is True
    assert wd.postpone_reasons() == []
    conds["no_active_gpu_session"] = False
    conds["router_queue_empty"] = False
    wd2 = WindowDetector(conditions=dict(conds), config=WindowConfig(max_wait_s=3600))
    assert wd2.window_open() is False
    reasons = wd2.postpone_reasons()
    assert "no_active_gpu_session" in reasons and "router_queue_empty" in reasons


def test_cp07_window_max_wait_no_infinite():
    wd = WindowDetector(conditions={}, config=WindowConfig(max_wait_s=10))
    waited = wd.wait_until_open(clock_tick=lambda _e: None, budget_s=11)
    assert waited == "budget_exceeded"  # bounded, never infinite
    wd2 = WindowDetector(
        conditions={k: True for k in WindowConfig.condition_names()},
        config=WindowConfig(max_wait_s=10),
    )
    assert wd2.wait_until_open(clock_tick=lambda _e: None, budget_s=1) == "opened"


def test_cp08_orchestration_success_path_orders_steps_and_audits():
    log = AuditLog(clock=Clock())
    order: list[str] = []
    orch = TransitionOrchestrator(clock=Clock(), audit=log)
    ok = orch.run(
        name="switch-192k-to-512k",
        steps=[lambda: order.append("s1"), lambda: order.append("s2")],
        rollbacks=[lambda: order.append("r1"), lambda: order.append("r2")],
        timeout_s=30,
        retry_budget=2,
        sleeper=lambda _s: None,
    )
    assert ok is True
    assert order == ["s1", "s2"]  # rollbacks not executed on success
    assert any(r["detail"] == "switch-192k-to-512k" for r in log.records())


def test_cp09_orchestration_timeout_rolls_back_in_reverse():
    log = AuditLog(clock=Clock())
    order: list[str] = []
    orch = TransitionOrchestrator(clock=Clock(), audit=log)

    def slow_step():
        raise TimeoutError("step exceeded")

    ok = orch.run(
        name="t",
        steps=[lambda: order.append("s1"), slow_step],
        rollbacks=[lambda: order.append("r1"), lambda: order.append("r2")],
        timeout_s=1,
        retry_budget=0,
        sleeper=lambda _s: None,
    )
    assert ok is False
    assert order == ["s1", "r2", "r1"]  # rollback in reverse order


def test_cp10_retry_budget_exhausted_then_rollback():
    log = AuditLog(clock=Clock())
    attempts = {"n": 0}
    orch = TransitionOrchestrator(clock=Clock(), audit=log)

    def flaky():
        attempts["n"] += 1
        raise RuntimeError("fail")

    ok = orch.run(
        name="r",
        steps=[flaky],
        rollbacks=[lambda: None],
        timeout_s=5,
        retry_budget=3,
        sleeper=lambda _s: None,
    )
    assert ok is False
    assert (
        attempts["n"] == 3 + 1
    )  # initial + 3 retries? budget semantics: max 3 attempts total
    assert attempts["n"] <= 4


def test_cp11_cancellation_stops_mid_plan():
    log = AuditLog(clock=Clock())
    orch = TransitionOrchestrator(clock=Clock(), audit=log)
    token = orch.cancel_token()
    order: list[str] = []

    def step2():
        orch.cancel(token)
        order.append("s2")

    ok = orch.run(
        name="c",
        steps=[lambda: order.append("s1"), step2, lambda: order.append("s3")],
        rollbacks=[lambda: order.append("rb")],
        timeout_s=5,
        retry_budget=0,
        sleeper=lambda _s: None,
        cancel_token=token,
    )
    assert ok is False
    assert "s3" not in order  # stopped after cancellation


def test_cp12_process_recovery_revalidates_before_restore():
    from optimizer_platform.modules.runtime_readiness_integration import (
        ReadinessEvent,
        ReadinessGate,
    )

    gate = ReadinessGate(clock=Clock())
    gate.record(
        ReadinessEvent(
            model_id="old-model", generation=1, lease_holder="pid-old", ready=True
        )
    )
    planner = RecoveryPlanner(gate=gate, clock=Clock())
    plan = planner.plan_recovery(
        lost_model_id="new-model",
        previous_pin="old-model",
        previous_generation=1,
        lease_holder="pid-old",
    )
    assert plan.revalidates_readiness is True
    assert plan.restorable is True  # old model ready + lease matches
    plan2 = planner.plan_recovery("new-model", "old-model", 1, "pid-OTHER")
    assert plan2.restorable is False and "lease" in plan2.escalate_reason.lower()


def test_cp13_audit_chain_integrity_and_tamper_detection():
    log = AuditLog(clock=Clock())
    log.record("start", detail="a")
    log.record("step", detail="b")
    assert log.verify_chain() is True
    log._entries[0]["detail"] = "tampered"
    assert log.verify_chain() is False


def test_cp14_checkpoint_persistence_and_restore():
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "cp.json"
        cp = Checkpoint(path=path, clock=Clock())
        cp.save(state={"phase": "mid-transition", "generation": 3})
        cp2 = Checkpoint(path=path, clock=Clock())
        restored = cp2.load()
        assert restored["state"]["phase"] == "mid-transition"
        assert restored["state"]["generation"] == 3
        assert restored["checkpoint_version"] == 1


def test_cp15_watchdog_heartbeat_staleness():
    clock = Clock()
    wd = Watchdog(clock=clock, heartbeat_budget_s=5)
    wd.beat()
    assert wd.tick(elapsed_s=3) == "ok"
    assert wd.tick(elapsed_s=6) == "stale"  # no beat within budget


def test_cp16_gpu_independence_full_stack_without_gpu_processes():
    # No basalt/llama-swap process exists anywhere; control plane still functions.
    table = FakeProcessTable([_proc(50, 10, "some-other-service")])
    prober = RuntimeProber(table=table, clock=Clock())
    assert prober.discover("basalt") == []  # absent, not an error
    obs = LeaseObserver(
        table=table,
        read_lock=lambda _n: {"pid": 50, "start_ticks": 10, "resource": "gpu:0"},
    )
    assert obs.observe("gpu_0.lock").stale is False
    orch = TransitionOrchestrator(clock=Clock(), audit=AuditLog(clock=Clock()))
    assert (
        orch.run(
            name="x",
            steps=[lambda: None],
            rollbacks=[lambda: None],
            timeout_s=1,
            retry_budget=0,
            sleeper=lambda _s: None,
        )
        is True
    )
