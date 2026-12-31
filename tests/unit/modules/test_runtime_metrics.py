"""CPU-only unit tests for runtime metrics and the audit journal (RT08).

Spec §5 metric names, structured events with correlation ids, and spec test 20
(corrupt/truncated journal fails closed and preserves forensic evidence).
"""

import json

import pytest

from optimizer_platform.modules.operations.runtime_audit import (
    SPEC_METRICS,
    AuditJournal,
    JournalCorruption,
    RuntimeAuditor,
    RuntimeMetrics,
)


def test_spec_metric_names_exist():
    assert SPEC_METRICS == frozenset({
        "llm_worker_state",
        "llm_worker_restart_total",
        "llm_router_restart_total",
        "llm_gpu_lease_owner",
        "llm_gpu_lease_conflict_total",
        "llm_gpu_lease_stale_total",
        "llm_model_load_duration_seconds",
        "llm_model_ready_total",
        "llm_inflight_requests",
        "llm_request_cancel_total",
        "llm_request_timeout_total",
        "llm_worker_gpu_memory_bytes",
        "llm_reconciliation_mismatch_total",
    })


def test_counter_and_gauge():
    metrics = RuntimeMetrics()
    metrics.inc("llm_worker_restart_total")
    metrics.inc("llm_worker_restart_total")
    metrics.set_gauge("llm_inflight_requests", 3)
    snapshot = metrics.snapshot()
    assert snapshot["counters"]["llm_worker_restart_total"] == 2
    assert snapshot["gauges"]["llm_inflight_requests"] == 3
    with pytest.raises(ValueError):
        metrics.inc("not_a_spec_metric")


def test_journal_roundtrip(tmp_path):
    path = tmp_path / "audit-journal.jsonl"
    journal = AuditJournal(path)
    event = journal.append("ModelReady", model_id="qwen4", correlation_id="c1")
    assert event["event_id"] and event["correlation_id"] == "c1"
    loaded = AuditJournal(path).load()
    assert len(loaded) == 1
    assert loaded[0]["kind"] == "ModelReady"
    assert loaded[0]["model_id"] == "qwen4"


def test_corrupt_journal_fails_closed_preserving_evidence(tmp_path):
    path = tmp_path / "audit-journal.jsonl"
    journal = AuditJournal(path)
    journal.append("WorkerSpawned", model_id="qwen4")
    journal.append("ModelReady", model_id="qwen4")
    before = path.read_text(encoding="utf-8")
    with open(path, "a", encoding="utf-8") as fh:
        fh.write('{"kind": "Truncated", "event_id": "x"\n')  # truncated line
    corrupted = path.read_text(encoding="utf-8")
    with pytest.raises(JournalCorruption) as exc_info:
        AuditJournal(path).load()
    assert exc_info.value.line_no == 3
    # forensic evidence preserved: file untouched, valid lines still readable positionally
    assert path.read_text(encoding="utf-8") == corrupted
    assert corrupted.startswith(before)


def test_emit_carries_correlation(tmp_path):
    auditor = RuntimeAuditor(tmp_path / "audit.jsonl")
    auditor.emit("GpuLeaseAcquired", model="qwen4", correlation_id="c9", causation_id="c8")
    event = auditor.events()[0]
    assert event["correlation_id"] == "c9"
    assert event["causation_id"] == "c8"
