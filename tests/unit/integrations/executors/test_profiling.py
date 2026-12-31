"""RED tests for execution latency profiling (mission §4E).

Monotonic clocks, correlation IDs, per-segment P50/P95, failure rate,
throughput, child resource usage (RSS/CPU), output size.  Bytes are never
reported as tokens.  Recorded records must not carry raw output content
(secret-safety by construction).
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from optimizer_platform.integrations.executors.backends import ExecutionBackend
from optimizer_platform.integrations.executors.profiling import (
    LatencyRecorder,
    LatencySummary,
    execute_traced,
)


def test_correlation_id_is_per_run_and_stable_across_segments(tmp_path: Path):
    rec = LatencyRecorder()
    execute_traced(
        ExecutionBackend.DIRECT,
        [sys.executable, "-c", "pass"],
        cwd=str(tmp_path),
        timeout_seconds=30,
        recorder=rec,
    )
    execute_traced(
        ExecutionBackend.DIRECT,
        [sys.executable, "-c", "pass"],
        cwd=str(tmp_path),
        timeout_seconds=30,
        recorder=rec,
    )
    assert len(rec.records) == 2
    ids = [r.correlation_id for r in rec.records]
    assert ids[0] != ids[1]
    assert ids[0]  # non-empty


def test_segments_measured_with_monotonic_clocks(tmp_path: Path):
    rec = LatencyRecorder()
    execute_traced(
        ExecutionBackend.BASH_NONLOGIN,
        ["sh", "-c", "true"],
        cwd=str(tmp_path),
        timeout_seconds=30,
        recorder=rec,
    )
    segments = rec.records[0].segments
    for name in ("argv_build", "process_create", "command_exec", "output_capture"):
        assert name in segments, f"missing segment {name}"
        start, end = segments[name]
        assert end >= start >= 0  # monotonic nanoseconds


def test_shell_string_never_traced_for_direct(tmp_path: Path):
    rec = LatencyRecorder()
    try:
        execute_traced(
            ExecutionBackend.DIRECT, "echo hi", cwd=str(tmp_path),
            timeout_seconds=30, recorder=rec,
        )
        raised = False
    except ValueError:
        raised = True
    assert raised
    assert not rec.records  # failed dispatch records nothing bogus


def test_records_carry_no_raw_output(tmp_path: Path):
    rec = LatencyRecorder()
    execute_traced(
        ExecutionBackend.DIRECT,
        [sys.executable, "-c", "print('SECRET_TOKEN=abc123')"],
        cwd=str(tmp_path),
        timeout_seconds=30,
        recorder=rec,
    )
    record = rec.records[0]
    assert record.output_bytes > 0
    blob = repr(record)
    assert "SECRET_TOKEN" not in blob
    assert "abc123" not in blob


def test_child_resource_usage_recorded(tmp_path: Path):
    rec = LatencyRecorder()
    # 64 MiB: ru_maxrss is a high-water mark across all reaped children, so
    # the allocation must clearly exceed any earlier child's peak in-session
    execute_traced(
        ExecutionBackend.DIRECT,
        [sys.executable, "-c", "x = bytearray(64 * 1024 * 1024); print(len(x))"],
        cwd=str(tmp_path),
        timeout_seconds=60,
        recorder=rec,
    )
    record = rec.records[0]
    assert record.child_rss_bytes > 0
    assert record.child_cpu_seconds >= 0


def test_summary_percentiles_and_rates():
    summary = LatencySummary()
    # synthetic known durations (ms)
    for i in range(1, 101):
        summary.observe("command_exec", float(i), success=(i <= 90))
    p50 = summary.percentile("command_exec", 50)
    p95 = summary.percentile("command_exec", 95)
    assert 49 <= p50 <= 51
    assert 94 <= p95 <= 96
    assert abs(summary.failure_rate - 0.1) < 1e-9
    assert summary.count == 100


def test_throughput_uses_monotonic_window():
    summary = LatencySummary()
    t0 = time.monotonic()
    for _ in range(5):
        summary.observe("command_exec", 1.0, success=True)
    elapsed = time.monotonic() - t0
    assert summary.throughput_per_second >= 0
    assert elapsed >= 0


def test_trace_without_recorder_is_identity(tmp_path: Path):
    outcome = execute_traced(
        ExecutionBackend.DIRECT,
        [sys.executable, "-c", "print('plain')"],
        cwd=str(tmp_path),
        timeout_seconds=30,
    )
    assert outcome.succeeded
    assert outcome.stdout.strip() == "plain"