"""J-01 regression: concurrent GPU-lease acquisition must be atomic.

Judge repro (var/runs/runtime-hardening-20261231/judge/judge-repros.py j01)
showed DOUBLE_ACQUIRE=YES: two PersistentGpuLease instances sharing one SQLite
file both passed the exclusivity check because _swept/next_epoch/put ran as
separate transactions. These tests pin the repair: transaction-level
serialization (BEGIN IMMEDIATE), database-level uniqueness, bounded
SQLITE_BUSY retry, fencing-generation consistency and no leaked transactions.

CPU-only. The storm test uses INDEPENDENT PROCESSES with separate database
connections (never process-local locks).
"""

import multiprocessing
import queue as queue_module
import sqlite3
import threading
import time

import pytest

from optimizer_platform.infrastructure.persistence.lease_store import SqliteLeaseStore
from optimizer_platform.modules.operations.gpu_lease_store import (
    LeaseDenied,
    PersistentGpuLease,
)

ATTEMPTS = 100  # acceptance: at least 100 concurrent acquisition attempts
STORM_DEADLINE_SECONDS = 90.0


def _storm_worker(db_path: str, barrier, result_queue, idx: int) -> None:
    """One independent process: own store instance => own DB connection."""
    store = SqliteLeaseStore(db_path)
    lease = PersistentGpuLease(store, budget_mib=16384, ttl_seconds=60.0)
    barrier.wait(timeout=60)
    try:
        fenced = lease.acquire("qwen4", 8192, owner=f"proc-{idx}", wait_seconds=8.0)
        result_queue.put(("ok", idx, fenced.token, fenced.epoch))
    except Exception as exc:  # LeaseDenied / LeaseWaitTimeout are the expected losers
        result_queue.put(("denied", idx, type(exc).__name__, ""))


def test_100_independent_processes_yield_exactly_one_active_owner(tmp_path):
    db = tmp_path / "lease.sqlite3"
    SqliteLeaseStore(db)  # create schema once; workers only open connections
    ctx = multiprocessing.get_context("fork")
    barrier = ctx.Barrier(ATTEMPTS)
    result_queue = ctx.Queue()
    procs = [
        ctx.Process(target=_storm_worker, args=(str(db), barrier, result_queue, i))
        for i in range(ATTEMPTS)
    ]
    for proc in procs:
        proc.start()

    results = []
    deadline = time.monotonic() + STORM_DEADLINE_SECONDS
    try:
        while len(results) < ATTEMPTS:
            remaining = deadline - time.monotonic()
            assert remaining > 0, f"storm stalled with {len(results)}/{ATTEMPTS} results"
            results.append(result_queue.get(timeout=min(remaining, 30.0)))
    finally:
        for proc in procs:
            proc.join(timeout=15)
            if proc.is_alive():
                proc.terminate()
                proc.join(timeout=5)

    winners = [r for r in results if r[0] == "ok"]
    losers = [r for r in results if r[0] == "denied"]
    assert len(winners) == 1, f"expected exactly one winner, got {winners}"
    assert len(winners) + len(losers) == ATTEMPTS

    store = SqliteLeaseStore(db)
    records = store.load()
    # zero duplicate active leases
    assert len(records) == 1, f"expected 1 active record, got {len(records)}: {records}"
    # the single record is the winner's (no stale generation accepted)
    assert records[0].token == winners[0][2]
    assert records[0].epoch == winners[0][3]

    # no leaked transactions: an unrelated writer gets the write lock at once
    probe = sqlite3.connect(db, timeout=0.5)
    try:
        probe.execute("BEGIN IMMEDIATE")
        probe.execute("ROLLBACK")
    finally:
        probe.close()

    # fencing generation stays monotonic and the store remains fully usable
    lease = PersistentGpuLease(store, budget_mib=16384, ttl_seconds=60.0)
    lease.release(records[0].token, owner=records[0].owner)
    assert store.load() == []
    nxt = lease.acquire("qwen4", 8192, owner="proc-next", wait_seconds=0)
    assert store.load()[0].epoch > records[0].epoch


def test_two_instances_separate_connections_barrier_race(tmp_path):
    """Threads over two SqliteLeaseStore instances (separate connections each)
    mirroring the judge repro, asserting the repaired contract."""
    db = tmp_path / "lease.sqlite3"
    store_a = SqliteLeaseStore(db)
    store_b = SqliteLeaseStore(db)
    lease_a = PersistentGpuLease(store_a, budget_mib=16384, ttl_seconds=60.0)
    lease_b = PersistentGpuLease(store_b, budget_mib=16384, ttl_seconds=60.0)
    results: list[tuple[str, object]] = []
    lock = threading.Lock()
    barrier = threading.Barrier(2)

    def go(lease, model):
        barrier.wait(timeout=10)
        try:
            fenced = lease.acquire(model, 8192, owner=model, wait_seconds=0.5)
            item = ("ok", fenced.token)
        except (LeaseDenied, Exception) as exc:
            item = ("denied", type(exc).__name__)
        with lock:
            results.append(item)

    threads = [
        threading.Thread(target=go, args=(lease_a, "m1")),
        threading.Thread(target=go, args=(lease_b, "m2")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    winners = [r for r in results if r[0] == "ok"]
    assert len(winners) == 1, f"expected exactly one winner, got {results}"
    assert len(store_a.load()) == 1
    assert len(store_b.load()) == 1
    assert store_a.load() == store_b.load()


def test_legacy_store_without_transactional_acquire_still_denies_second(tmp_path):
    """Stores without try_acquire keep the documented single-process behavior
    (domain fallback path), so fake stores in unit tests remain valid."""

    class MinimalStore:
        def __init__(self):
            self.records = []
            self._epoch = 0

        def load(self):
            return list(self.records)

        def put(self, record):
            self.records.append(record)

        def delete(self, token, epoch):
            before = len(self.records)
            self.records = [r for r in self.records if not (r.token == token and r.epoch == epoch)]
            return len(self.records) < before

        def next_epoch(self):
            self._epoch += 1
            return self._epoch

        def takeover_stale(self, now):
            return []

    store = MinimalStore()
    lease = PersistentGpuLease(store, budget_mib=16384, ttl_seconds=60.0)
    lease.acquire("qwen4", 8192, owner="a")
    with pytest.raises(LeaseDenied):
        lease.acquire("qwen4-v2", 8192, owner="b", wait_seconds=0)