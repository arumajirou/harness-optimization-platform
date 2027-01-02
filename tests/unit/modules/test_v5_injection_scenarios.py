"""Campaign v5 §11: integrated CPU failure-injection scenarios.

Each of the 16 named scenarios injects a fault through the REAL campaign
modules (session_stale_guard, thinking_request_control,
runtime_readiness_integration, independent_control_plane) and asserts the
observable outcome. CPU-only, no GPU, no network, no production writes.
"""

from optimizer_platform.modules.injection_scenarios import (
    SCENARIOS,
    run_all,
    run_scenario,
)


def test_it00_registry_has_exactly_16_scenarios():
    assert len(SCENARIOS) == 16
    assert len(set(SCENARIOS)) == 16


def test_it01_control_plane_down_detected_as_stale():
    r = run_scenario("control_plane_down")
    assert r.passed is True
    assert r.outcome == "stale"


def test_it02_router_down_health_probe_false():
    r = run_scenario("router_down")
    assert r.passed is True and r.outcome == "unhealthy"


def test_it03_basalt_down_absent_not_error():
    r = run_scenario("basalt_down")
    assert r.passed is True and r.outcome == "absent"


def test_it04_pid_reuse_identity_rejected():
    r = run_scenario("pid_reuse")
    assert r.passed is True and r.outcome == "identity_mismatch"


def test_it05_stale_lease_observed():
    r = run_scenario("stale_lease")
    assert r.passed is True and r.outcome == "stale"


def test_it06_readiness_failure_blocks_serve():
    r = run_scenario("readiness_failure")
    assert r.passed is True and r.outcome == "not_ready"


def test_it07_generation_mismatch_rejected():
    r = run_scenario("generation_mismatch")
    assert r.passed is True and r.outcome == "stale_generation"


def test_it08_session_competition_isolated():
    r = run_scenario("session_competition")
    assert r.passed is True and r.outcome == "isolated"


def test_it09_agent_subagent_competition_guarded():
    r = run_scenario("agent_subagent_competition")
    assert r.passed is True and r.outcome == "child_violation"


def test_it10_duplicate_request_suppressed():
    r = run_scenario("duplicate_request")
    assert r.passed is True and r.outcome == "suppressed"


def test_it11_background_foreground_fail_open():
    r = run_scenario("background_request")
    assert r.passed is True and r.outcome == "fail_open"


def test_it12_timeout_rolls_back():
    r = run_scenario("timeout")
    assert r.passed is True and r.outcome == "rolled_back"


def test_it13_retry_within_budget():
    r = run_scenario("retry")
    assert r.passed is True and r.outcome == "recovered"


def test_it14_rollback_on_exhausted_retry():
    r = run_scenario("rollback")
    assert r.passed is True and r.outcome == "rolled_back"


def test_it15_process_recovery_revalidated():
    r = run_scenario("process_recovery")
    assert r.passed is True and r.outcome == "restorable"


def test_it16_checkpoint_restore_roundtrip():
    r = run_scenario("checkpoint_restore")
    assert r.passed is True and r.outcome == "restored"


def test_it17_run_all_green():
    results = run_all()
    assert len(results) == 16
    assert all(r.passed for r in results.values()), {
        k: v.outcome for k, v in results.items() if not v.passed
    }
