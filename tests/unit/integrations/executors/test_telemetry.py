"""Regression tests for the permanent telemetry sink (R05/R06/R10, mission §3).

- cross-process appends stay intact (flock)
- persistence failures are counted and surfaced, never silent
- tail reads are bounded (no whole-file loads)
- 0600 permissions, single-generation rotation, command fingerprints
  (never raw commands), W3C trace ids
"""
from __future__ import annotations

import json
import multiprocessing
import stat
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO / "src"))

from optimizer_platform.integrations.executors.telemetry import (
    TelemetryRecord,
    TelemetrySink,
    command_fingerprint,
    new_trace_ids,
)


def _record(i: int) -> TelemetryRecord:
    return TelemetryRecord(
        correlation_id=f"c{i:04d}",
        consumer="test",
        backend="direct",
        wall_ms=float(i),
        success=True,
        output_bytes=i,
    )


def test_concurrent_processes_append_intact(tmp_path: Path):
    path = tmp_path / "shared.jsonl"

    def worker(n: int) -> None:
        sink = TelemetrySink(path)
        for i in range(25):
            assert sink.emit(_record(n * 100 + i))

    procs = [multiprocessing.Process(target=worker, args=(n,)) for n in range(4)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(timeout=30)
    lines = path.read_text().splitlines()
    assert len(lines) == 100
    ids = {json.loads(line)["correlation_id"] for line in lines}
    assert len(ids) == 100  # no torn/lost lines


def test_file_permissions_restrictive(tmp_path: Path):
    path = tmp_path / "perm.jsonl"
    sink = TelemetrySink(path)
    sink.emit(_record(1))
    mode = stat.S_IMODE(path.stat().st_mode)
    assert mode & 0o077 == 0  # no group/other bits


def test_rotation_single_generation(tmp_path: Path):
    path = tmp_path / "rot.jsonl"
    sink = TelemetrySink(path, max_bytes=200)
    for i in range(40):
        sink.emit(_record(i))
    assert path.with_suffix(".jsonl.1").exists()
    one_record = len(json.dumps({**_record(0).__dict__}, default=str)) + 2
    # rotation fires at >= max_bytes before each append, so the live file
    # can hold at most one record beyond the threshold
    assert path.stat().st_size < max(200 + one_record, 2 * one_record)
    recent = sink.read_recent(limit=5)
    assert len(recent) <= 5


def test_emit_failure_counted_and_warned(tmp_path: Path, capsys, monkeypatch):
    # a directory where the "file" must live blocks creation
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory")
    import threading

    import optimizer_platform.integrations.executors.telemetry as tel_mod

    monkeypatch.setattr(tel_mod, "_WARNED", threading.Event())  # order-proof
    monkeypatch.setattr(tel_mod, "_failure_count", 0)
    sink = TelemetrySink(blocker / "nested.jsonl")
    before = sink.process_failure_count
    assert sink.emit(_record(1)) is False
    assert sink.process_failure_count == before + 1
    captured = capsys.readouterr()
    assert "telemetry" in captured.err  # surfaced once, not silent


def test_tail_read_bounded_and_correct(tmp_path: Path):
    path = tmp_path / "big.jsonl"
    sink = TelemetrySink(path)
    total = 5000
    for i in range(total):
        sink.emit(_record(i))
    assert path.stat().st_size > 100_000
    recent = sink.read_recent(limit=10)
    assert [r["correlation_id"] for r in recent] == [f"c{i:04d}" for i in range(total - 10, total)]


def test_command_fingerprint_is_not_the_command():
    fp = command_fingerprint(["git", "commit", "-m", "SECRET_TOKEN=abc"])
    assert len(fp) == 16
    assert "SECRET_TOKEN" not in fp
    assert fp != command_fingerprint(["git", "status"])


def test_trace_ids_w3c_shape():
    trace, span = new_trace_ids()
    assert len(trace) == 32 and all(c in "0123456789abcdef" for c in trace)
    assert len(span) == 16 and all(c in "0123456789abcdef" for c in span)