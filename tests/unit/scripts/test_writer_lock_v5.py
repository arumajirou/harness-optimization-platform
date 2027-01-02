"""RED tests for writer_lock V5 repair (§2.2 audit): live-owner protection,
PID-reuse detection, reclaim race safety, corrupt-lock refusal, evidence log."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "quality" / "writer_lock.py"


def _run(op: str, lock_dir: Path, name: str = "w", timeout: float = 1.0, **kw) -> subprocess.CompletedProcess:
    cmd = [sys.executable, str(SCRIPT), op, "--name", name, "--lock-dir", str(lock_dir),
           "--timeout", str(timeout)]
    for k, v in kw.items():
        flag = f"--{k.replace('_', '-')}"
        cmd.append(flag) if v is True else cmd.extend([flag, str(v)])
    return subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=30)


def _write_lock(lock_dir: Path, meta: dict, name: str = "w") -> Path:
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock = lock_dir / f"{name}.lock"
    lock.write_text(json.dumps(meta))
    return lock


def test_live_owner_with_old_lock_is_not_reclaimed(tmp_path):
    """D1: a LIVE owner must keep its lock no matter how old the lock is."""
    lock_dir = tmp_path / "locks"
    old_start = "2020-01-01T00:00:00Z"
    _write_lock(lock_dir, {"pid": os.getpid(), "start_utc": old_start})
    r = _run("acquire", lock_dir, timeout=0.6)
    assert r.returncode == 1
    assert "REFUSED" in r.stderr
    assert "RECLAIMED" not in r.stderr


def test_dead_pid_lock_is_reclaimed(tmp_path):
    """Dead-PID staleness must still work (regression guard for D1 fix)."""
    lock_dir = tmp_path / "locks"
    # pid 4 is init-like on any linux system and never ours; use a definitely dead pid
    dead = 2**30 - 2
    _write_lock(lock_dir, {"pid": dead, "start_utc": "2026-01-01T00:00:00Z"})
    r = _run("acquire", lock_dir, timeout=2.0)
    assert r.returncode == 0
    assert "ACQUIRED" in r.stdout


def test_corrupt_lock_is_refused_not_deleted(tmp_path):
    """D4: corrupt metadata must not be silently reclaimed (owner unknown)."""
    lock_dir = tmp_path / "locks"
    lock = lock_dir / "w.lock"
    lock_dir.mkdir(parents=True)
    lock.write_text("{corrupt json")
    r = _run("acquire", lock_dir, timeout=0.6)
    assert r.returncode == 1
    assert lock.exists(), "corrupt lock must survive refusal"
    assert "CORRUPT" in r.stderr


def test_release_writes_evidence(tmp_path):
    """D5: acquire/release must append evidence lines when --record is given."""
    lock_dir = tmp_path / "locks"
    a = _run("acquire", lock_dir, timeout=2.0, record=True)
    assert a.returncode == 0
    rel = _run("release", lock_dir, record=True)
    assert rel.returncode == 0
    log = lock_dir / "writer_lock_evidence.jsonl"
    assert log.exists()
    lines = [json.loads(x) for x in log.read_text().splitlines() if x.strip()]
    ops = [x["op"] for x in lines]
    assert "acquire" in ops and "release" in ops
    assert all("ts" in x and "pid" in x for x in lines)


def test_acquire_refuses_when_holder_alive_and_times_out_explicitly(tmp_path):
    """Explicit timeout behavior: REFUSED timeout with rc=1, holder untouched."""
    lock_dir = tmp_path / "locks"
    _write_lock(lock_dir, {"pid": os.getpid(), "start_utc": "2026-01-01T00:00:00Z"})
    t0 = time.monotonic()
    r = _run("acquire", lock_dir, timeout=0.8)
    elapsed = time.monotonic() - t0
    assert r.returncode == 1
    assert "timeout" in r.stderr.lower()
    assert elapsed >= 0.5
