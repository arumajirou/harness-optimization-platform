"""Step A — read-only GPU lease monitor (v2.0 Phase 5).

Inspects lease state from the two coexisting systems observed in production
(launcher-side flock + PR#69-style lease records) and reports anomalies for the
evidence manifest. The monitor NEVER acquires, renews, releases or writes lease
state: it is a pure observer (ROUTER_INTEGRATION.md §3 single lease authority —
no second lease manager is created).

Record schema follows PR#69 runtime_reliability/lease.py LeaseRecord
(owner, pid, start_time, boot_id, expires_at); PID alone never identifies a
process. Missing identity keys are fail-closed (LeaseRecordCorrupt).
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

REQUIRED_KEYS = ("owner", "pid", "start_time", "boot_id", "expires_at")


class LeaseRecordCorrupt(ValueError):
    """A lease record is missing required identity keys (fail-closed)."""


@dataclass(frozen=True)
class FlockHolder:
    path: str
    pid: int
    lock_type: str


@dataclass(frozen=True)
class GpuHolder:
    pid: int
    used_mib: int


@dataclass(frozen=True)
class LeaseObservation:
    owner: str
    pid: int
    start_time: str
    boot_id: str
    expires_at: float


@dataclass(frozen=True)
class Anomaly:
    kind: str
    detail: str


ANOMALY_GPU_BUSY_NO_LEASE = "GPU_BUSY_NO_LEASE"
ANOMALY_STALE_LEASE = "STALE_LEASE"
ANOMALY_CROSS_BOOT_LEASE = "CROSS_BOOT_LEASE"
ANOMALY_DOUBLE_LEASE_SYSTEMS = "DOUBLE_LEASE_SYSTEMS"
ANOMALY_FLOCK_WITHOUT_RECORD = "FLOCK_WITHOUT_RECORD"


def parse_lslocks(text: str) -> list[FlockHolder]:
    """Extract FLOCK holders from `lslocks` output (command pid TYPE ... path)."""
    holders: list[FlockHolder] = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 7 or "FLOCK" not in parts:
            continue
        try:
            pid = int(parts[1])
        except ValueError:
            continue
        holders.append(FlockHolder(path=parts[-1], pid=pid, lock_type="FLOCK"))
    return holders


def parse_lease_record(text: str) -> LeaseObservation:
    """Restore a PR#69-style lease record; missing keys are fail-closed."""
    data = json.loads(text)
    missing = [k for k in REQUIRED_KEYS if k not in data]
    if missing:
        raise LeaseRecordCorrupt(f"lease record missing keys: {missing}")
    return LeaseObservation(
        owner=str(data["owner"]),
        pid=int(data["pid"]),
        start_time=str(data["start_time"]),
        boot_id=str(data["boot_id"]),
        expires_at=float(data["expires_at"]),
    )


def assess(
    now: float,
    boot_id: str,
    gpu_holders: list[GpuHolder],
    lease_records: list[LeaseObservation],
    flock_holders: list[FlockHolder],
) -> list[Anomaly]:
    """Pure anomaly assessment over observed lease state (no side effects)."""
    anomalies: list[Anomaly] = []
    if gpu_holders and not lease_records and not flock_holders:
        anomalies.append(
            Anomaly(
                ANOMALY_GPU_BUSY_NO_LEASE,
                "GPU compute active with no lease record and no flock holder",
            )
        )
    for rec in lease_records:
        if rec.expires_at < now:
            anomalies.append(
                Anomaly(ANOMALY_STALE_LEASE, f"lease {rec.owner} expired (pid {rec.pid})")
            )
        if rec.boot_id != boot_id:
            anomalies.append(
                Anomaly(
                    ANOMALY_CROSS_BOOT_LEASE,
                    f"lease {rec.owner} from foreign boot {rec.boot_id}",
                )
            )
    if flock_holders and lease_records:
        flock_pids = {h.pid for h in flock_holders}
        for rec in lease_records:
            if rec.pid not in flock_pids:
                anomalies.append(
                    Anomaly(
                        ANOMALY_DOUBLE_LEASE_SYSTEMS,
                        f"lease owner pid {rec.pid} diverges from flock holders {sorted(flock_pids)}",
                    )
                )
                break
    if gpu_holders and not lease_records and flock_holders:
        anomalies.append(
            Anomaly(
                ANOMALY_FLOCK_WITHOUT_RECORD,
                "GPU busy and flock held but PR#69-style lease record absent (unwired system)",
            )
        )
    return anomalies


def build_report(
    now: float,
    boot_id: str,
    gpu_holders: list[GpuHolder],
    lease_records: list[LeaseObservation],
    flock_holders: list[FlockHolder],
    anomalies: list[Anomaly],
) -> dict:
    """Pure report data for the evidence manifest. Never writes anything."""
    payload = {
        "now": now,
        "boot_id": boot_id,
        "gpu_holders": [{"pid": h.pid, "used_mib": h.used_mib} for h in gpu_holders],
        "lease_records": [
            {
                "owner": r.owner,
                "pid": r.pid,
                "start_time": r.start_time,
                "boot_id": r.boot_id,
                "expires_at": r.expires_at,
            }
            for r in lease_records
        ],
        "flock_holders": [
            {"path": h.path, "pid": h.pid, "lock_type": h.lock_type} for h in flock_holders
        ],
        "anomalies": [{"kind": a.kind, "detail": a.detail} for a in anomalies],
    }
    canonical = json.dumps(payload, sort_keys=True)
    return {
        "read_only": True,
        "anomaly_count": len(anomalies),
        "input_sha256": hashlib.sha256(canonical.encode()).hexdigest(),
        "observations": payload,
    }