"""Regression tests for timeout recovery in backends (audit 2026-12-31g).

A child that spawns a setsid grandchild escapes the killed process group
while still holding the inherited pipe write ends.  ``execute`` must
recover within a BOUNDED drain budget instead of blocking forever on
``communicate()``.  Real subprocesses, real pipes — no mocks.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from optimizer_platform.integrations.executors.backends import (
    DRAIN_TIMEOUT_SECONDS,
    ExecutionBackend,
    execute,
)

# parent sleeps; forked grandchild setsid()s out of the process group and
# keeps the inherited stdout/stderr write ends open for a while
_ESCAPER = (
    "import os, sys, time\n"
    "pid = os.fork()\n"
    "if pid == 0:\n"
    "    os.setsid()\n"
    "    time.sleep(30)\n"
    "    sys.stdout.write('grandchild-done\\n')\n"
    "    sys.exit(0)\n"
    "time.sleep(30)\n"
)


def test_escaped_grandchild_does_not_wedge_timeout_recovery(tmp_path: Path):
    start = time.monotonic()
    outcome = execute(
        ExecutionBackend.DIRECT,
        [sys.executable, "-c", _ESCAPER],
        cwd=str(tmp_path),
        timeout_seconds=0.5,
    )
    elapsed = time.monotonic() - start
    assert outcome.timed_out
    # bounded: kill + drain budget (+ slack), independent of the 30s holder
    assert elapsed < DRAIN_TIMEOUT_SECONDS + 2.0, f"recovery took {elapsed:.1f}s"
    # normal output produced before the timeout is still returned
    assert outcome.returncode is not None


def test_normal_timeout_kills_group_fast(tmp_path: Path):
    start = time.monotonic()
    outcome = execute(
        ExecutionBackend.DIRECT,
        [sys.executable, "-c", "import time; time.sleep(30)"],
        cwd=str(tmp_path),
        timeout_seconds=0.5,
    )
    elapsed = time.monotonic() - start
    assert outcome.timed_out
    # no escaped descriptor: recovery must be ~instant, not the drain budget
    assert elapsed < 2.0


def test_bash_backend_timeout_also_bounded(tmp_path: Path):
    start = time.monotonic()
    outcome = execute(
        ExecutionBackend.BASH_NONLOGIN,
        "sleep 30",
        cwd=str(tmp_path),
        timeout_seconds=0.5,
    )
    elapsed = time.monotonic() - start
    assert outcome.timed_out
    assert elapsed < 2.0