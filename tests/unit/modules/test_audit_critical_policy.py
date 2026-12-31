"""J-04 policy tests: critical lifecycle audit write failures must escalate.

Explicit policy (ADR-RH-005 addendum): audit write failures never block
lifecycle control flow (fail-open for control flow, authorization is
auditor-independent), but failures on critical lifecycle kinds must be
recorded as bounded in-memory escalations and surfaced through the CLI
audit/lifecycle output — never silently tolerated.
"""

from optimizer_platform.modules.operations.runtime_audit import (
    CRITICAL_LIFECYCLE_KINDS,
    AuditJournal,
    RuntimeAuditor,
)


def _blocked(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    return blocker


def test_critical_kinds_defined():
    assert {
        "stop_model",
        "switch_model",
        "recover",
        "ModelStopRequested",
        "ModelStartRequested",
        "RecoveryBlocked",
    } <= CRITICAL_LIFECYCLE_KINDS


def test_auditor_critical_gap_recorded(tmp_path):
    auditor = RuntimeAuditor(_blocked(tmp_path) / "audit.jsonl")
    auditor.emit("stop_model", model="qwen4")
    snap = auditor.gaps_snapshot()
    assert snap["write_failures"] == 1
    assert snap["critical_gaps_total"] == 1
    assert snap["critical_gaps"][0]["kind"] == "stop_model"
    assert snap["critical_gaps"][0]["model"] == "qwen4"


def test_auditor_noncritical_counted_only(tmp_path):
    auditor = RuntimeAuditor(_blocked(tmp_path) / "audit.jsonl")
    auditor.emit("tick")
    snap = auditor.gaps_snapshot()
    assert snap["write_failures"] == 1
    assert snap["critical_gaps_total"] == 0
    assert snap["critical_gaps"] == []


def test_denied_suffix_is_critical(tmp_path):
    auditor = RuntimeAuditor(_blocked(tmp_path) / "audit.jsonl")
    auditor.emit("stop_model_denied", result="denied")
    assert auditor.gaps_snapshot()["critical_gaps_total"] == 1


def test_journal_critical_gap_recorded(tmp_path):
    journal = AuditJournal(_blocked(tmp_path) / "journal.jsonl")
    journal.append("ModelStopRequested", model_id="qwen4")
    snap = journal.gaps_snapshot()
    assert snap["write_failures"] == 1
    assert snap["critical_gaps"][0]["kind"] == "ModelStopRequested"
    assert snap["critical_gaps"][0]["model_id"] == "qwen4"


def test_fail_open_control_flow_preserved(tmp_path):
    auditor = RuntimeAuditor(_blocked(tmp_path) / "audit.jsonl")
    auditor.emit("switch_model", model="qwen4-v2")  # must not raise
    assert auditor.write_failures == 1
    assert auditor.gaps_snapshot()["critical_gaps_total"] == 1


def test_gaps_bounded_total_kept(tmp_path):
    auditor = RuntimeAuditor(_blocked(tmp_path) / "audit.jsonl")
    for _ in range(200):
        auditor.emit("switch_model", model="qwen4-v2")
    snap = auditor.gaps_snapshot()
    assert snap["critical_gaps_total"] == 200
    assert len(snap["critical_gaps"]) <= 128
