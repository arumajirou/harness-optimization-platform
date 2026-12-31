"""CPU-only unit tests for worker ownership verification (runtime hardening RT04).

Spec tests 2 (Router CGroup contains no model Worker), 11 (PID reuse safely
detected) and 15 (unknown ownership quarantined, never FREE) at the domain level.
"""

from optimizer_platform.modules.operations.runtime_ownership import (
    ProcessObservation,
    find_cgroup_violations,
    verify_ownership,
)
from optimizer_platform.modules.operations.runtime_state import WorkerIdentity

ROUTER_CG = "/sys/fs/cgroup/system.slice/opencode-router.service"
WORKER_CG = "/sys/fs/cgroup/system.slice/model-worker@qwen4.service"


def _identity(**kw) -> WorkerIdentity:
    fields = {
        "unit_name": "model-worker@qwen4.service",
        "pid": 4242,
        "process_start_ticks": 100,
        "boot_id": "boot-a",
        "cgroup": WORKER_CG,
        "endpoint": "http://127.0.0.1:8080",
        "config_hash": "a" * 64,
    }
    fields.update(kw)
    return WorkerIdentity(**fields)


def _obs(**kw) -> ProcessObservation:
    fields = {
        "pid": 4242,
        "start_ticks": 100,
        "boot_id": "boot-a",
        "cgroup": WORKER_CG,
        "cmd_fingerprint": "b" * 64,
    }
    fields.update(kw)
    return ProcessObservation(**fields)


def test_ownership_match_ok():
    result = verify_ownership(_identity(), _obs())
    assert result.matched is True
    assert result.quarantine is False
    assert result.reason == ""


def test_pid_reuse_rejected():
    result = verify_ownership(_identity(), _obs(start_ticks=999))
    assert result.matched is False
    assert result.quarantine is False
    assert "pid_reuse" in result.reason


def test_boot_id_change_rejected():
    result = verify_ownership(_identity(), _obs(boot_id="boot-b"))
    assert result.matched is False
    assert "boot_id" in result.reason


def test_cgroup_mismatch_rejected():
    result = verify_ownership(_identity(), _obs(cgroup=ROUTER_CG))
    assert result.matched is False
    assert "cgroup" in result.reason


def test_unknown_observation_quarantined():
    result = verify_ownership(_identity(), None)
    assert result.matched is False
    assert result.quarantine is True
    assert "unknown" in result.reason


def test_cgroup_isolation_holds():
    members = {
        ROUTER_CG: {1000},
        WORKER_CG: {4242},
    }
    assert find_cgroup_violations(ROUTER_CG, members, {4242}) == []


def test_cgroup_violation_detected():
    # worker spawned inside the router cgroup (the failure mode spec test 2 forbids)
    members = {
        ROUTER_CG: {1000, 4242},
        WORKER_CG: set(),
    }
    assert find_cgroup_violations(ROUTER_CG, members, {4242}) == [4242]


def test_cgroup_subtree_violation_detected():
    members = {
        ROUTER_CG: {1000},
        ROUTER_CG + "/child.scope": {4242},
    }
    assert find_cgroup_violations(ROUTER_CG, members, {4242}) == [4242]
