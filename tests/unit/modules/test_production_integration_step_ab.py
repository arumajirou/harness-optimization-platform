"""TDD regression tests for RUNTIME RELIABILITY PRODUCTION REMEDIATION v2.0 (Phase 5).

Step A — read-only GPU lease monitor (production_integration.lease_monitor)
Step B — client config drift detection + human-applied fix proposal
         (production_integration.drift_fix)

Design source: phase7/STEP_AB_DESIGN.md, phase7/ROUTER_INTEGRATION.md (§3 single
lease authority), phase7/SESSION_POLICY_V2.md (§1 slots). PR#69 invariants
inherited: lease record schema (owner/pid/start_time/boot_id/expires_at),
propose_fix never overwrites original, backup_dir traversal guard.

No SDK/DB/GPU/network. RED-first: modules imported inside tests until implemented.
The existing 13 remediation-design tests (test_remediation_design.py) are untouched.
"""
import hashlib
import json

import pytest

LSLOCKS_SAMPLE = (
    "python          3243890  FLOCK        WRITE 0          0          0 "
    "/home/az/.local/state/dedicated-engine-validation/gpu.lock\n"
    "python          3243890  FLOCK   172B WRITE 0          0          0 "
    "/home/az/.local/state/loto-harness/leases/gpu_0.lock\n"
)

LEASE_RECORD_JSON = json.dumps({
    "owner": "basalt-launcher",
    "pid": 3243928,
    "start_time": "1234567",
    "boot_id": "boot-abc",
    "expires_at": 9999999999.0,
})


# ---------- Step A: read-only lease monitor ----------


def test_a1_parse_lslocks_extracts_flock_holders():
    from optimizer_platform.modules.production_integration.lease_monitor import (
        parse_lslocks,
    )

    holders = parse_lslocks(LSLOCKS_SAMPLE)
    assert len(holders) == 2
    assert {h.pid for h in holders} == {3243890}
    assert {h.path for h in holders} == {
        "/home/az/.local/state/dedicated-engine-validation/gpu.lock",
        "/home/az/.local/state/loto-harness/leases/gpu_0.lock",
    }
    assert all(h.lock_type == "FLOCK" for h in holders)


def test_a2_parse_lease_record_rejects_incomplete_record():
    from optimizer_platform.modules.production_integration.lease_monitor import (
        LeaseRecordCorrupt,
        parse_lease_record,
    )

    with pytest.raises(LeaseRecordCorrupt):
        parse_lease_record(json.dumps({"owner": "x", "pid": 1}))
    # complete record round-trips
    rec = parse_lease_record(LEASE_RECORD_JSON)
    assert rec.owner == "basalt-launcher"
    assert rec.boot_id == "boot-abc"
    assert rec.expires_at == 9999999999.0


def test_a3_gpu_busy_without_any_lease_flags_anomaly():
    from optimizer_platform.modules.production_integration.lease_monitor import (
        ANOMALY_GPU_BUSY_NO_LEASE,
        GpuHolder,
        assess,
    )

    anomalies = assess(
        now=1000.0,
        boot_id="boot-abc",
        gpu_holders=[GpuHolder(pid=3243928, used_mib=15138)],
        lease_records=[],
        flock_holders=[],
    )
    assert ANOMALY_GPU_BUSY_NO_LEASE in {a.kind for a in anomalies}


def test_a4_expired_lease_flagged_stale():
    from optimizer_platform.modules.production_integration.lease_monitor import (
        ANOMALY_STALE_LEASE,
        LeaseObservation,
        assess,
    )

    rec = LeaseObservation(owner="old", pid=111, start_time="1", boot_id="boot-abc", expires_at=500.0)
    anomalies = assess(now=1000.0, boot_id="boot-abc", gpu_holders=[], lease_records=[rec], flock_holders=[])
    assert ANOMALY_STALE_LEASE in {a.kind for a in anomalies}


def test_a5_cross_boot_lease_flagged_reclaim_candidate():
    from optimizer_platform.modules.production_integration.lease_monitor import (
        ANOMALY_CROSS_BOOT_LEASE,
        LeaseObservation,
        assess,
    )

    rec = LeaseObservation(owner="old-boot", pid=222, start_time="2", boot_id="boot-OLD", expires_at=99999.0)
    anomalies = assess(now=1000.0, boot_id="boot-abc", gpu_holders=[], lease_records=[rec], flock_holders=[])
    assert ANOMALY_CROSS_BOOT_LEASE in {a.kind for a in anomalies}


def test_a6_flock_record_divergence_flags_double_lease_systems():
    from optimizer_platform.modules.production_integration.lease_monitor import (
        ANOMALY_DOUBLE_LEASE_SYSTEMS,
        FlockHolder,
        GpuHolder,
        LeaseObservation,
        assess,
    )

    rec = LeaseObservation(owner="pr69", pid=999, start_time="9", boot_id="boot-abc", expires_at=99999.0)
    flock = [FlockHolder(path="/x/gpu_0.lock", pid=3243890, lock_type="FLOCK")]
    anomalies = assess(
        now=1000.0,
        boot_id="boot-abc",
        gpu_holders=[GpuHolder(pid=3243928, used_mib=1)],
        lease_records=[rec],
        flock_holders=flock,
    )
    assert ANOMALY_DOUBLE_LEASE_SYSTEMS in {a.kind for a in anomalies}


def test_a7_clean_state_reports_no_anomalies():
    from optimizer_platform.modules.production_integration.lease_monitor import (
        FlockHolder,
        GpuHolder,
        LeaseObservation,
        assess,
    )

    rec = LeaseObservation(owner="ok", pid=3243890, start_time="3243890", boot_id="boot-abc", expires_at=99999.0)
    flock = [FlockHolder(path="/x/gpu_0.lock", pid=3243890, lock_type="FLOCK")]
    gpu = [GpuHolder(pid=3243928, used_mib=1)]
    anomalies = assess(now=1000.0, boot_id="boot-abc", gpu_holders=gpu, lease_records=[rec], flock_holders=flock)
    assert anomalies == []


def test_a8_monitor_is_read_only(tmp_path):
    from optimizer_platform.modules.production_integration.lease_monitor import (
        build_report,
    )

    report = build_report(
        now=1000.0,
        boot_id="boot-abc",
        gpu_holders=[],
        lease_records=[],
        flock_holders=[],
        anomalies=[],
    )
    assert report["read_only"] is True
    assert report["anomaly_count"] == 0
    # the monitor never writes state: report is pure data, nothing is created
    assert list(tmp_path.iterdir()) == []
    # observations are bound by sha256 for the evidence manifest
    assert len(report["input_sha256"]) == 64


# ---------- Step B: client config drift + human-applied fix ----------


def _expected():
    from optimizer_platform.modules.production_integration.drift_fix import ClientConfig

    return [
        ClientConfig(
            client="opencode",
            slots={
                "default": "swift-harness-512k",
                "build": "swift-harness-512k",
                "plan": "swift-harness-512k",
                "session": "swift-plain-192k",
            },
        ),
        ClientConfig(client="hermes", slots={"default": "swift-plain-192k"}),
    ]


def test_b1_detect_drift_reports_slot_mismatch():
    from optimizer_platform.modules.production_integration.drift_fix import (
        ClientConfig,
        detect_drift,
    )

    actual = [
        ClientConfig(
            client="opencode",
            slots={
                "default": "swift-plain-192k",  # drift: expected harness-512k
                "build": "swift-harness-512k",
                "plan": "swift-harness-512k",
                "session": "swift-plain-192k",
            },
        )
    ]
    findings = detect_drift(_expected()[:1], actual)
    assert len(findings) == 1
    assert findings[0].slot == "default"
    assert findings[0].expected == "swift-harness-512k"
    assert findings[0].actual == "swift-plain-192k"


def test_b2_detect_drift_reports_missing_slot():
    from optimizer_platform.modules.production_integration.drift_fix import (
        ClientConfig,
        detect_drift,
    )

    actual = [ClientConfig(client="opencode", slots={"default": "swift-harness-512k"})]
    findings = detect_drift(_expected()[:1], actual)
    missing = {f.slot for f in findings if f.actual is None}
    assert {"build", "plan", "session"} <= missing


def test_b3_detect_drift_clean_when_matched():
    from optimizer_platform.modules.production_integration.drift_fix import detect_drift

    expected = _expected()
    assert detect_drift(expected, expected) == []


def test_b4_propose_fix_writes_backup_and_candidate_with_sha256(tmp_path):
    from optimizer_platform.modules.production_integration.drift_fix import propose_fix

    original = tmp_path / "opencode.json"
    original.write_text('{"default": "old"}')
    proposal = propose_fix(original, '{"default": "new"}', backup_dir=tmp_path / "backup")
    assert proposal.backup_path.exists()
    assert proposal.candidate_path.exists()
    old_hash = hashlib.sha256(b'{"default": "old"}').hexdigest()
    new_hash = hashlib.sha256(b'{"default": "new"}').hexdigest()
    assert proposal.original_sha256 == old_hash
    assert proposal.backup_sha256 == old_hash
    assert proposal.candidate_sha256 == new_hash


def test_b5_propose_fix_never_modifies_original(tmp_path):
    from optimizer_platform.modules.production_integration.drift_fix import propose_fix

    original = tmp_path / "hermes.yaml"
    original.write_text("default_model: old")
    before = original.read_text()
    propose_fix(original, "default_model: new", backup_dir=tmp_path / "b")
    assert original.read_text() == before


def test_b6_propose_fix_rejects_escaping_backup_dir(tmp_path):
    from optimizer_platform.modules.production_integration.drift_fix import propose_fix

    original = tmp_path / "cfg.json"
    original.write_text("{}")
    with pytest.raises(ValueError):
        propose_fix(original, "{}", backup_dir=tmp_path.parent / "elsewhere-stepb")