"""GPU lease domain policy: acquisition, stale recovery, expiry, revalidation.

Pure tests: no filesystem, no flock, no GPU. Negative controls follow the
2026-12-31 campaign failure (another client grabbed the GPU during grace).
"""
from optimizer_platform.modules.benchmarks.gpu_lease import (
    LeaseHolder,
    LeaseObservation,
    decide_acquire,
    revalidate_before_stop,
)

NOW = 1_000_000.0
TTL = 600.0


def holder(pid: int = 100, starttime: int = 11, campaign: str = "camp-A",
           expires_at: float = NOW + TTL) -> LeaseHolder:
    return LeaseHolder(
        pid=pid, ppid=1, starttime=starttime, cgroup="/slice", exe="/bin/x",
        campaign=campaign, acquired_at=NOW - 10.0, expires_at=expires_at,
    )


def alive(*pids: int):
    """Liveness oracle: only these pids are alive with matching starttime."""
    def check(h: LeaseHolder) -> bool:
        return h.pid in pids
    return check


def obs(flock_state: str = "FREE", flock_holders: tuple[int, ...] = (),
        metadata: LeaseHolder | None = None) -> LeaseObservation:
    return LeaseObservation(flock_state=flock_state, flock_holders=flock_holders,
                            metadata=metadata)


# ------------------------------------------------------------ acquisition


def test_acquire_when_nothing_holds():
    d = decide_acquire(obs(), now=NOW, self_pid=200, ttl=TTL, holder_alive=alive())
    assert d.allowed and d.action == "ACQUIRE"


def test_concurrent_client_holding_flock_is_refused():
    d = decide_acquire(obs("HELD", (300,)), now=NOW, self_pid=200, ttl=TTL,
                       holder_alive=alive())
    assert not d.allowed
    assert "300" in d.reason


def test_self_holding_is_idempotent_acquire():
    d = decide_acquire(obs("HELD", (200,)), now=NOW, self_pid=200, ttl=TTL,
                       holder_alive=alive(200))
    assert d.allowed and d.action == "ACQUIRE"


def test_unknown_probe_is_never_free():
    d = decide_acquire(obs("UNKNOWN"), now=NOW, self_pid=200, ttl=TTL,
                       holder_alive=alive())
    assert not d.allowed
    assert "UNKNOWN" in d.reason or "unknown" in d.reason.lower()


# ------------------------------------------------------------ stale recovery


def test_dead_holder_metadata_allows_takeover():
    d = decide_acquire(obs(metadata=holder(100)), now=NOW, self_pid=200, ttl=TTL,
                       holder_alive=alive())  # pid 100 dead
    assert d.allowed and d.action == "TAKEOVER"
    assert "stale" in d.reason.lower()


def test_replaced_pid_is_not_the_original_holder():
    # Same pid number, different starttime: the oracle (identity-aware) says dead.
    def alive_identity(h: LeaseHolder) -> bool:
        return h.pid == 100 and h.starttime == 99  # current process has a new starttime
    d = decide_acquire(obs(metadata=holder(100, starttime=11)), now=NOW, self_pid=200,
                       ttl=TTL, holder_alive=alive_identity)
    assert d.allowed and d.action == "TAKEOVER"


def test_alive_unexpired_holder_without_flock_is_refused():
    d = decide_acquire(obs(metadata=holder(100)), now=NOW, self_pid=200, ttl=TTL,
                       holder_alive=alive(100))
    assert not d.allowed


def test_expired_alive_holder_refused_without_wedge_verdict():
    h = holder(100, expires_at=NOW - 5.0)
    d = decide_acquire(obs(metadata=h), now=NOW, self_pid=200, ttl=TTL,
                       holder_alive=alive(100))
    assert not d.allowed
    assert "expire" in d.reason.lower() or "wedge" in d.reason.lower()


def test_expired_holder_taken_over_only_with_independent_wedge_verdict():
    h = holder(100, expires_at=NOW - 5.0)
    d = decide_acquire(obs(metadata=h), now=NOW, self_pid=200, ttl=TTL,
                       holder_alive=alive(100), wedged_verdict=True)
    assert d.allowed and d.action == "TAKEOVER"


def test_no_metadata_but_flock_held_by_other_is_refused():
    d = decide_acquire(obs("HELD", (300,)), now=NOW, self_pid=200, ttl=TTL,
                       holder_alive=alive())
    assert not d.allowed


# ------------------------------------------------------------ revalidation


def test_revalidate_ok_when_we_hold_and_metadata_matches():
    h = holder(200)
    ok, reason = revalidate_before_stop(
        obs("HELD", (200,), h), expected=h, holder_alive=alive(200))
    assert ok and reason == ""


def test_revalidate_refuses_when_flock_no_longer_ours():
    h = holder(200)
    ok, reason = revalidate_before_stop(
        obs("HELD", (300,), h), expected=h, holder_alive=alive(200))
    assert not ok and reason


def test_revalidate_refuses_when_metadata_replaced():
    ok, reason = revalidate_before_stop(
        obs("HELD", (200,), holder(300, campaign="camp-B")),
        expected=holder(200), holder_alive=alive(200))
    assert not ok and "metadata" in reason.lower()


def test_revalidate_refuses_when_expected_holder_dead():
    h = holder(200)
    ok, reason = revalidate_before_stop(
        obs("HELD", (200,), h), expected=h, holder_alive=alive())
    assert not ok and reason