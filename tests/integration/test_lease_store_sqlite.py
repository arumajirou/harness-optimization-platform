"""Integration tests for the SQLite-backed GPU lease store (runtime hardening Task 2).

Two PersistentGpuLease instances share one SQLite file, simulating two
supervisor processes. CPU-only, deterministic (FakeClock, tmp SQLite).
"""

import pytest

from optimizer_platform.infrastructure.persistence.lease_store import SqliteLeaseStore
from optimizer_platform.modules.operations.gpu_lease_store import (
    LeaseDenied,
    PersistentGpuLease,
)


class FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


def test_two_supervisors_mutually_exclusive(tmp_path):
    clock = FakeClock()
    store_a = SqliteLeaseStore(tmp_path / "lease.sqlite3")
    store_b = SqliteLeaseStore(tmp_path / "lease.sqlite3")
    sup_a = PersistentGpuLease(store_a, budget_mib=16384, ttl_seconds=60.0, clock=clock)
    sup_b = PersistentGpuLease(store_b, budget_mib=16384, ttl_seconds=60.0, clock=clock)

    lease_a = sup_a.acquire("qwen4", 8192, owner="sup-a")
    with pytest.raises(LeaseDenied):
        sup_b.acquire("qwen4-v2", 8192, owner="sup-b", wait_seconds=0)

    sup_a.release(lease_a.token, owner="sup-a")
    lease_b = sup_b.acquire("qwen4-v2", 8192, owner="sup-b")
    assert lease_b.model == "qwen4-v2"


def test_recovery_loads_unexpired_lease(tmp_path):
    clock = FakeClock()
    store_a = SqliteLeaseStore(tmp_path / "lease.sqlite3")
    sup_a = PersistentGpuLease(store_a, budget_mib=16384, ttl_seconds=60.0, clock=clock)
    lease = sup_a.acquire("qwen4", 8192, owner="sup-a")

    # "supervisor restart": fresh store instance over the same file
    store_b = SqliteLeaseStore(tmp_path / "lease.sqlite3")
    sup_b = PersistentGpuLease(store_b, budget_mib=16384, ttl_seconds=60.0, clock=clock)
    assert lease.token in sup_b.active()
    assert sup_b.active()[lease.token].owner == "sup-a"


def test_stale_lease_reclaimed_after_restart(tmp_path):
    clock = FakeClock()
    store_a = SqliteLeaseStore(tmp_path / "lease.sqlite3")
    sup_a = PersistentGpuLease(store_a, budget_mib=16384, ttl_seconds=10.0, clock=clock)
    lease = sup_a.acquire("qwen4", 8192, owner="sup-a")
    clock.advance(20.0)

    store_b = SqliteLeaseStore(tmp_path / "lease.sqlite3")
    sup_b = PersistentGpuLease(store_b, budget_mib=16384, ttl_seconds=10.0, clock=clock)
    reclaimed = store_b.takeover_stale(clock.t)
    assert [r.token for r in reclaimed] == [lease.token]
    # a new supervisor can now acquire
    fresh = sup_b.acquire("qwen4-v2", 8192, owner="sup-b", wait_seconds=0)
    assert fresh.model == "qwen4-v2"


def test_legacy_schema_migration(tmp_path):
    """A pre-RT03 database opens cleanly: missing columns are added, the old
    lease stays visible (no destructive migration)."""
    import sqlite3

    db = tmp_path / "lease.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value INTEGER NOT NULL)")
        conn.execute("INSERT INTO meta VALUES ('epoch', 0)")
        conn.execute(
            "CREATE TABLE leases (token INTEGER PRIMARY KEY, model TEXT NOT NULL,"
            " vram_mib INTEGER NOT NULL, owner TEXT, expires_at REAL NOT NULL,"
            " in_use INTEGER NOT NULL, epoch INTEGER NOT NULL)"
        )
        conn.execute("INSERT INTO leases VALUES (7, 'qwen4', 8192, 'sup-a', 2000.0, 0, 7)")

    store = SqliteLeaseStore(db)
    recs = store.load()
    assert len(recs) == 1
    assert recs[0].token == 7
    assert recs[0].model == "qwen4"
    assert recs[0].gpu_uuid == "gpu-0"  # migrated default
    assert recs[0].state == "leased"
