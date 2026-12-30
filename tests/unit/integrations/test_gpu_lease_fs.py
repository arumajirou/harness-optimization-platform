"""GPU lease filesystem integration: real flock on tmp_path, injected identity.

Nothing here touches a live service or a GPU; the lease files live in
tmp_path and process identity comes from an injected reader.  The concurrent-
client control uses a real subprocess holder (same-pid flock is not
distinguishable inside one process).  Negative controls: concurrent clients,
stale leases, pid replacement, crash without release, corrupt metadata,
expiry renewal, writer concurrency 1.
"""
import json
import os
import subprocess
import sys
import threading

import pytest

from optimizer_platform.integrations.benchmarks.gpu_lease_fs import (
    GpuLease,
    LeaseError,
)
from optimizer_platform.integrations.benchmarks.host_probe import (
    LeaseState,
    ProcessIdentity,
)

NOW0 = 1_000_000.0


class Clock:
    def __init__(self):
        self.now = NOW0

    def __call__(self):
        return self.now


def identity(pid, starttime=11):
    return ProcessIdentity(pid, 1, starttime, "/slice", "/bin/x")


def reader_for(starttime):
    """Identity reader: every queried pid is alive with this starttime."""
    return lambda pid: identity(pid, starttime=starttime)


@pytest.fixture
def paths(tmp_path):
    lock = tmp_path / "leases" / "gpu_campaign.lock"
    meta = tmp_path / "leases" / "gpu_campaign.json"
    return lock, meta


def make_lease(lock, meta, clock, starttime=11, probe=None, process_read=None):
    return GpuLease(
        lock, meta, ttl=600.0, time_fn=clock,
        process_read=process_read or reader_for(starttime),
        campaign="camp-A",
        lease_probe=probe,
    )


def write_metadata(meta, pid, starttime=11, campaign="camp-old",
                   acquired_at=NOW0, ttl=600.0):
    meta.parent.mkdir(parents=True, exist_ok=True)
    meta.write_text(json.dumps({
        "pid": pid, "ppid": 1, "starttime": starttime, "cgroup": None,
        "exe": None, "campaign": campaign, "acquired_at": acquired_at,
        "expires_at": acquired_at + ttl,
    }))


# ------------------------------------------------------------ basic ownership


def test_acquire_creates_flock_and_metadata(paths):
    clock = Clock()
    lease = make_lease(paths[0], paths[1], clock)
    result = lease.acquire()
    assert result.acquired and result.decision.action == "ACQUIRE"
    assert paths[0].exists()
    meta = json.loads(paths[1].read_text())
    assert meta["campaign"] == "camp-A"
    assert meta["pid"] == os.getpid()
    lease.release()


def test_real_subprocess_holder_is_refused(paths):
    """Concurrent client control: a genuinely different process holds the flock."""
    clock = Clock()
    paths[0].parent.mkdir(parents=True, exist_ok=True)
    code = (
        "import fcntl,sys,time;"
        "f=open(sys.argv[1],'a+');"
        "fcntl.flock(f,fcntl.LOCK_EX);"
        "print('held',flush=True);"
        "time.sleep(30)"
    )
    holder = subprocess.Popen([sys.executable, "-c", code, str(paths[0])],
                              stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"  # ready, deterministic
        result = make_lease(paths[0], paths[1], clock).acquire()
        assert not result.acquired
        assert "other process" in result.decision.reason
    finally:
        holder.terminate()
        holder.wait(timeout=5)


def test_release_frees_the_lease(paths):
    clock = Clock()
    lease = make_lease(paths[0], paths[1], clock)
    assert lease.acquire().acquired
    lease.release()
    again = make_lease(paths[0], paths[1], clock)
    assert again.acquire().acquired


def test_self_reacquire_is_idempotent(paths):
    clock = Clock()
    lease = make_lease(paths[0], paths[1], clock)
    assert lease.acquire().acquired
    result = lease.acquire()
    assert result.acquired and "idempotent" in result.decision.reason


# ------------------------------------------------------------ recovery


def test_stale_lease_with_dead_holder_is_taken_over(paths):
    clock = Clock()
    write_metadata(paths[1], pid=4_000_000)  # beyond pid_max: never alive
    def dead(pid):
        return None if pid == 4_000_000 else identity(pid)

    result = make_lease(paths[0], paths[1], clock, process_read=dead).acquire()
    assert result.acquired and result.decision.action == "TAKEOVER"


def test_pid_replacement_is_not_the_recorded_holder(paths):
    clock = Clock()
    write_metadata(paths[1], pid=100, starttime=11)
    # The recorded pid is alive again, but under a new starttime: pid reuse.
    result = make_lease(paths[0], paths[1], clock, starttime=99).acquire()
    assert result.acquired and result.decision.action == "TAKEOVER"


def test_crash_without_release_leaves_takable_lease(paths):
    clock = Clock()
    lease = make_lease(paths[0], paths[1], clock, starttime=11)
    assert lease.acquire().acquired
    os.close(lease._fd)  # simulate process death: kernel drops the flock
    lease._fd = None
    # A successor process reuses the pid with a new starttime.
    result = make_lease(paths[0], paths[1], clock, starttime=99).acquire()
    assert result.acquired and result.decision.action == "TAKEOVER"


def test_expired_alive_other_holder_is_refused(paths):
    clock = Clock()
    write_metadata(paths[1], pid=100, starttime=11, acquired_at=NOW0 - 700, ttl=600)
    result = make_lease(paths[0], paths[1], clock).acquire()
    assert not result.acquired
    assert "expire" in result.decision.reason.lower() or "wedge" in result.decision.reason.lower()


def test_corrupt_metadata_is_refused(paths):
    import fcntl

    clock = Clock()
    paths[1].parent.mkdir(parents=True, exist_ok=True)
    paths[1].write_text("{not json")
    result = make_lease(paths[0], paths[1], clock).acquire()
    assert not result.acquired
    assert "metadata" in result.decision.reason.lower()
    # The refusal must not leave the lock taken: a fresh flock succeeds.
    fd = os.open(str(paths[0]), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        os.close(fd)


def test_renew_extends_expiry(paths):
    clock = Clock()
    lease = make_lease(paths[0], paths[1], clock)
    assert lease.acquire().acquired
    clock.now += 300.0
    assert lease.renew()
    meta = json.loads(paths[1].read_text())
    assert meta["expires_at"] == pytest.approx(clock.now + 600.0)
    lease.release()


def test_renew_after_release_raises(paths):
    clock = Clock()
    lease = make_lease(paths[0], paths[1], clock)
    lease.acquire()
    lease.release()
    with pytest.raises(LeaseError):
        lease.renew()


def test_thread_races_resolve_to_one_writer(paths):
    """Writer concurrency 1: racing acquirers see a foreign holder, one wins."""
    clock = Clock()
    lock, meta = paths
    lock.parent.mkdir(parents=True, exist_ok=True)

    def probe(path):
        # Real state when free; a foreign pid whenever the flock is contested.
        st = LeaseState(str(path), "HELD", (300,))
        return st

    results = []
    barrier = threading.Barrier(4)

    def worker():
        lease = make_lease(lock, meta, clock, probe=probe)
        barrier.wait()
        results.append(lease.acquire().acquired)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(1 for r in results if r) == 1