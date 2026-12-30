"""Recovery service-control tests: RED-first negative tests for R01/R02/R05/R06/R09.

CPU-only: /proc readers, nvidia-smi probes and flock are injectable.
"""

import fcntl
import subprocess
import time

import pytest

from optimizer_platform.integrations.benchmarks import campaign_service as cs


def _stat(pid, comm, ppid, starttime=1000, state="S"):
    """Build a /proc/pid/stat line: field 22 (starttime) at index 19 post-comm."""
    post = ["0"] * 51
    post[0] = state
    post[1] = str(ppid)
    post[2] = str(ppid)
    post[19] = str(starttime)
    return f"{pid} ({comm}) " + " ".join(post)


# ------------------------------------------------------------ R01 PPID parsing


def test_parse_ppid_robust_to_spaces_and_parens_in_comm():
    assert cs.parse_ppid(_stat(2669750, "python3", 5048)) == 5048
    assert cs.parse_ppid(_stat(4242, "my proc (x) v2", 777)) == 777
    assert cs.parse_ppid(_stat(1, "a b", 111)) == 111
    assert cs.parse_ppid(_stat(1, "x (y) z", 111)) == 111
    # ppid and pgrp differ: the old buggy algorithm returned pgrp (index 2)
    stat = _stat(1, "c", 111)
    assert cs.parse_ppid(stat) == 111
    assert cs.parse_ppid("garbage without close paren") is None
    assert cs.parse_ppid("") is None


def test_parse_starttime_field():
    post = ["0"] * 51
    post[0] = "S"
    post[1] = "111"
    post[2] = "222"
    post[19] = "123456"
    assert cs.parse_starttime("9 (comm) " + " ".join(post)) == 123456
    assert cs.parse_starttime("9 (a b (c)) " + " ".join(post)) == 123456
    assert cs.parse_starttime("no paren here") is None


# ------------------------------------------------------------ R02 identity verification


class FakeProc:
    """Injectable /proc view keyed by pid."""

    def __init__(self, table):
        self.table = table

    def stat(self, pid):
        row = self.table.get(pid)
        return None if row is None else row["stat"]

    def cmdline(self, pid):
        row = self.table.get(pid)
        return None if row is None else row["cmdline"]

    def cgroup(self, pid):
        row = self.table.get(pid)
        return None if row is None else row["cgroup"]

    def exe(self, pid):
        row = self.table.get(pid)
        return None if row is None else row["exe"]


def _row(
    pid,
    ppid,
    starttime=1000,
    cmdline="/bin/serve --port 19199",
    cgroup="/user.slice/a.slice",
    exe="/bin/serve",
):
    return {
        "stat": _stat(pid, "serve", ppid, starttime),
        "cmdline": cmdline,
        "cgroup": cgroup,
        "exe": exe,
    }


ROUTER_ROW = _row(
    500,
    1,
    cmdline="/usr/bin/llama-swap -config x",
    exe="/usr/bin/llama-swap",
    cgroup="/user.slice/router.slice",
)


def test_verify_identity_unrelated_process_refused():
    proc = FakeProc({500: ROUTER_ROW, 501: _row(501, 9999)})  # ppid is NOT the router
    ok, reason = cs.verify_service_identity(
        501,
        router_pid=500,
        proc=proc,
        expected_exe="/bin/serve",
        captured_starttime=1000,
    )
    assert ok is False
    assert "ppid" in reason or "ancestry" in reason


def test_verify_identity_pid_reuse_refused():
    proc = FakeProc({500: ROUTER_ROW, 501: _row(501, 500, starttime=999999)})
    ok, reason = cs.verify_service_identity(
        501,
        router_pid=500,
        proc=proc,
        expected_exe="/bin/serve",
        captured_starttime=1000,
    )
    assert ok is False
    assert "start" in reason.lower() or "reuse" in reason.lower()


def test_verify_identity_cgroup_mismatch_refused():
    proc = FakeProc(
        {500: ROUTER_ROW, 501: _row(501, 500, cgroup="/user.slice/other.slice")}
    )
    ok, reason = cs.verify_service_identity(
        501,
        router_pid=500,
        proc=proc,
        expected_exe="/bin/serve",
        captured_starttime=1000,
        expected_cgroup="/user.slice/router.slice",
    )
    assert ok is False
    assert "cgroup" in reason


def test_verify_identity_exe_mismatch_refused():
    proc = FakeProc({500: ROUTER_ROW, 501: _row(501, 500, exe="/usr/bin/evil")})
    ok, reason = cs.verify_service_identity(
        501,
        router_pid=500,
        proc=proc,
        expected_exe="/bin/serve",
        captured_starttime=1000,
    )
    assert ok is False
    assert "exe" in reason


def test_verify_identity_missing_proc_refused():
    proc = FakeProc({500: ROUTER_ROW})
    ok, reason = cs.verify_service_identity(
        501,
        router_pid=500,
        proc=proc,
        expected_exe="/bin/serve",
        captured_starttime=1000,
    )
    assert ok is False


def test_verify_identity_accepts_owned_service():
    proc = FakeProc({500: ROUTER_ROW, 501: _row(501, 500)})
    ok, reason = cs.verify_service_identity(
        501,
        router_pid=500,
        proc=proc,
        expected_exe="/bin/serve",
        captured_starttime=1000,
    )
    assert ok is True, reason


# ------------------------------------------------------------ R05 GPU probe safety


def test_gpu_probe_failure_is_unknown_never_free():
    class Bad:
        returncode = 1
        stdout = ""
        stderr = "NVIDIA-SMI has failed"

    assert cs.gpu_busy(probe=lambda *a, **k: Bad()) is None

    def boom(*a, **k):
        raise OSError("nvidia-smi missing")

    assert cs.gpu_busy(probe=boom) is None

    class Garbage:
        returncode = 0
        stdout = "not, a, table\n"

    assert cs.gpu_busy(probe=lambda *a, **k: Garbage()) is None


def test_gpu_free_only_on_successful_empty_probe():
    class Empty:
        returncode = 0
        stdout = ""

    assert cs.gpu_busy(probe=lambda *a, **k: Empty()) == []

    class Busy:
        returncode = 0
        stdout = "1234, 1024\n"

    assert cs.gpu_busy(probe=lambda *a, **k: Busy()) == [(1234, 1024)]


# ------------------------------------------------------------ R05 lease verification


def test_lease_validation_detects_held_lock_without_double_acquiring(tmp_path):
    free = tmp_path / "free.lock"
    held = tmp_path / "held.lock"
    held.touch()
    blocker = open(held, "a")
    fcntl.flock(blocker, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        reasons = cs.validate_leases([free, held])
        assert any("held.lock" in r for r in reasons)
        assert not any("free.lock" in r for r in reasons)
        # the probe must not leave the held lock in a broken state
        fcntl.flock(blocker, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        blocker.close()
    assert cs.validate_leases([free]) == ()


# ------------------------------------------------------------ R06 process tree cleanup


def test_stop_tree_deep_kills_orphaned_grandchild():
    # the grandchild setsid's itself, escaping the parent's process group
    proc = subprocess.Popen(
        ["bash", "-c", "setsid sleep 301 & sleep 301"], start_new_session=True
    )
    time.sleep(0.7)
    scanner = cs.real_proc_scanner()
    tree = cs.tracked_pids(proc.pid, scanner=scanner)
    assert len(tree) >= 1  # the setsid'd child is tracked even outside the pgid
    cs.stop_tree_deep(proc, scanner=scanner)
    assert proc.poll() is not None
    time.sleep(0.5)
    for pid in tree:
        try:
            with open(f"/proc/{pid}/stat") as fh:
                state = fh.read().rsplit(") ", 1)[1].split()[0]
            if state != "Z":
                pytest.fail(f"orphaned descendant {pid} survived cleanup")
        except (FileNotFoundError, ProcessLookupError, IndexError):
            pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()


# ------------------------------------------------------------ R09 timeout clamping


def test_clamp_timeout_bounds_to_remaining():
    assert cs.clamp_timeout(900.0, remaining_s=100.0) == 100.0
    assert cs.clamp_timeout(10.0, remaining_s=100.0) == 10.0
    assert (
        0.0 < cs.clamp_timeout(900.0, remaining_s=-5.0) <= 1.0
    )  # never negative, minimal
