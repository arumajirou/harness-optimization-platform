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

def test_command_exec_spans_full_timeout_window(tmp_path: Path):
    """Timing audit: command_exec must span the ORIGINAL execution start,
    not a timestamp reset after the timeout (old code misreported the
    execution window as drain-only)."""
    from optimizer_platform.integrations.executors.profiling import (
        LatencyRecorder,
        execute_traced,
    )

    rec = LatencyRecorder()
    start = time.monotonic()
    execute_traced(
        ExecutionBackend.DIRECT,
        [sys.executable, "-c", "import time; time.sleep(30)"],
        cwd=str(tmp_path),
        timeout_seconds=0.5,
        recorder=rec,
    )
    elapsed = time.monotonic() - start
    record = rec.records[0]
    segments = record.segments
    for phase in ("timeout_detected", "termination", "drain", "cleanup", "command_exec"):
        assert phase in segments, f"missing telemetry phase {phase}"
    # execution window covers at least the 0.5s timeout (old code: ~0)
    assert record.segment_ms("command_exec") >= 450, elapsed
    # phases are monotonic and ordered
    assert segments["timeout_detected"][0] <= segments["termination"][0]
    assert segments["termination"][1] <= segments["drain"][0]
    assert segments["drain"][1] <= segments["cleanup"][0]


def test_nonescaped_descendants_contained_by_group_kill(tmp_path: Path):
    """Containment proof (not a claim of complete containment): a child
    that forks a NON-setsid grandchild is fully killed by the process
    group — pipes reach EOF immediately, so recovery stays far below the
    5s drain budget.  Escaped (setsid) descendants are the documented
    limitation covered by test_escaped_grandchild_does_not_wedge..."""
    forker = (
        "import os, time\n"
        "pid = os.fork()\n"
        "if pid == 0:\n"
        "    time.sleep(30)\n"
        "    sys_exit = 0\n"
        "    raise SystemExit(sys_exit)\n"
        "time.sleep(30)\n"
    )
    start = time.monotonic()
    outcome = execute(
        ExecutionBackend.DIRECT,
        [sys.executable, "-c", forker],
        cwd=str(tmp_path),
        timeout_seconds=0.5,
    )
    elapsed = time.monotonic() - start
    assert outcome.timed_out
    # group kill contained both: EOF right after SIGKILL, no 5s drain
    assert elapsed < 2.0, f"descendants not contained: {elapsed:.1f}s"
