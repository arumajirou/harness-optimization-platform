"""CPU-only unit tests for the persistent GPU lease store (runtime hardening Task 2)."""

from dataclasses import dataclass, field

import pytest

from optimizer_platform.modules.operations.gpu_lease_store import (
    LeaseDenied,
    LeaseRecord,
    PersistentGpuLease,
)


@dataclass
class FakeStore:
    """In-memory LeaseStore double (protocol shape pinned by integration tests)."""

    records: dict[int, LeaseRecord] = field(default_factory=dict)
    _epoch: int = 0

    def load(self) -> list[LeaseRecord]:
        return list(self.records.values())

    def put(self, record: LeaseRecord) -> None:
        self.records[record.token] = record

    def delete(self, token: int, epoch: int) -> bool:
        rec = self.records.get(token)
        if rec is None or rec.epoch != epoch:
            return False
        del self.records[token]
        return True

    def next_epoch(self) -> int:
        self._epoch += 1
        return self._epoch

    def takeover_stale(self, now: float) -> list[LeaseRecord]:
        stale = [r for r in self.records.values() if r.expires_at <= now and not r.in_use]
        for rec in stale:
            self.records.pop(rec.token, None)
        return stale


class FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


def _lease(store: FakeStore, clock: FakeClock, **kw) -> PersistentGpuLease:
    return PersistentGpuLease(
        store,
        budget_mib=kw.pop("budget", 16384),
        ttl_seconds=kw.pop("ttl", 60.0),
        clock=clock,
    )


def test_acquire_persists_record():
    store, clock = FakeStore(), FakeClock()
    lease = _lease(store, clock).acquire("qwen4", 8192, owner="sup-1")
    assert lease.model == "qwen4"
    assert lease.vram_mib == 8192
    recs = store.load()
    assert len(recs) == 1
    assert recs[0].model == "qwen4"
    assert recs[0].owner == "sup-1"
    assert recs[0].epoch >= 1
    assert recs[0].expires_at == pytest.approx(clock.t + 60.0)
    assert lease.epoch == recs[0].epoch


def test_stale_epoch_release_denied():
    """Fencing: a record whose epoch moved on (takeover) rejects the old holder,
    even when the owner string is unchanged."""
    store, clock = FakeStore(), FakeClock()
    sup = _lease(store, clock)
    lease = sup.acquire("qwen4", 8192, owner="sup-1")
    store.put(
        LeaseRecord(
            token=lease.token,
            model="qwen4",
            vram_mib=8192,
            owner="sup-1",
            expires_at=clock.t + 60,
            in_use=False,
            epoch=lease.epoch + 7,
        )
    )
    with pytest.raises(LeaseDenied):
        sup.release(lease.token, owner="sup-1")
    # the stale record survives: release did not delete it
    assert lease.token in store.records


def test_takeover_stale_removes_expired():
    store, clock = FakeStore(), FakeClock()
    sup = _lease(store, clock, ttl=10.0)
    lease = sup.acquire("qwen4", 8192, owner="sup-1")
    clock.advance(20.0)
    stale = store.takeover_stale(clock.t)
    assert [r.token for r in stale] == [lease.token]
    assert store.load() == []


def test_exclusive_budget_denies_second():
    store, clock = FakeStore(), FakeClock()
    sup = _lease(store, clock)
    sup.acquire("qwen4", 8192, owner="sup-1")
    with pytest.raises(LeaseDenied):
        sup.acquire("qwen4-v2", 8192, owner="sup-2", wait_seconds=0)


def test_in_use_record_is_not_taken_over():
    store, clock = FakeStore(), FakeClock()
    sup = _lease(store, clock, ttl=10.0)
    lease = sup.acquire("qwen4", 8192, owner="sup-1")
    sup.set_in_use(lease.token, True, owner="sup-1")
    clock.advance(20.0)
    assert store.takeover_stale(clock.t) == []


def test_lease_record_carries_spec_fields():
    """Spec §3 GpuLease contract: gpu_uuid/owner/request_id/generation/boot_id/
    issued_at/heartbeat_at/expires_at/state are bound to the record."""
    store, clock = FakeStore(), FakeClock()
    sup = _lease(store, clock)
    sup.acquire(
        "qwen4", 8192, owner="sup-1",
        gpu_uuid="GPU-abc", request_id="r1", boot_id="boot-a",
    )
    rec = store.load()[0]
    assert rec.gpu_uuid == "GPU-abc"
    assert rec.request_id == "r1"
    assert rec.boot_id == "boot-a"
    assert rec.state == "leased"
    assert rec.issued_at == pytest.approx(clock.t)
    assert rec.heartbeat_at == pytest.approx(clock.t)
    assert rec.expires_at == pytest.approx(clock.t + 60.0)


def test_heartbeat_renew_updates_fields():
    store, clock = FakeStore(), FakeClock()
    sup = _lease(store, clock)
    lease = sup.acquire("qwen4", 8192, owner="sup-1")
    clock.advance(30.0)
    renewed = sup.renew(lease.token)
    assert renewed.heartbeat_at == pytest.approx(clock.t)
    assert renewed.expires_at == pytest.approx(clock.t + 60.0)


def test_expiry_while_in_use_blocks_second_worker():
    """Spec test 5: lease expiry with a live (in-use) worker never permits a second."""
    store, clock = FakeStore(), FakeClock()
    sup = _lease(store, clock, ttl=10.0)
    first = sup.acquire("qwen4", 8192, owner="sup-1")
    sup.set_in_use(first.token, True, owner="sup-1")
    clock.advance(60.0)
    assert store.takeover_stale(clock.t) == []
    with pytest.raises(LeaseDenied):
        sup.acquire("qwen4-v2", 8192, owner="sup-2", wait_seconds=0)
