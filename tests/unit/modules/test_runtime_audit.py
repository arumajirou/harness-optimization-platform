"""CPU-only unit tests for the runtime audit & evidence collector (Task 8)."""

import json
import threading

from optimizer_platform.modules.operations.runtime_audit import (
    ProvenanceSidecar,
    RuntimeAuditor,
)


def test_event_persisted_jsonl(tmp_path):
    auditor = RuntimeAuditor(tmp_path / "audit.jsonl")
    auditor.emit("lease_acquired", model="qwen4", owner="sup-1", epoch=3, sha256="a" * 64, result="ok")
    lines = (tmp_path / "audit.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    event = json.loads(lines[0])
    assert event["kind"] == "lease_acquired"
    assert event["model"] == "qwen4"
    assert event["epoch"] == 3
    assert auditor.events()[0]["kind"] == "lease_acquired"


def test_concurrent_emits_no_interleaving(tmp_path):
    auditor = RuntimeAuditor(tmp_path / "audit.jsonl")
    errors: list[str] = []

    def emit_many(thread_id: int):
        for i in range(10):
            auditor.emit("tick", model=f"m{thread_id}", owner=f"t{i}")

    threads = [threading.Thread(target=emit_many, args=(t,)) for t in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    lines = (tmp_path / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 80
    for line in lines:
        try:
            json.loads(line)
        except json.JSONDecodeError:
            errors.append(line)
    assert errors == []


def test_secret_fields_redacted(tmp_path):
    path = tmp_path / "audit.jsonl"
    auditor = RuntimeAuditor(path)
    auditor.emit("call", password="hunter2", api_token="abc123", note="public")
    text = path.read_text(encoding="utf-8")
    assert "hunter2" not in text
    assert "abc123" not in text
    assert "public" in text
    event = auditor.events()[0]
    assert event["password"] == "REDACTED"
    assert event["api_token"] == "REDACTED"


def test_write_failure_counted_not_raised(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    auditor = RuntimeAuditor(blocker / "audit.jsonl")  # NotADirectoryError on open
    auditor.emit("x")  # must not raise
    assert auditor.write_failures == 1


def test_sidecar_contains_sha(tmp_path):
    sidecar = ProvenanceSidecar(tmp_path / "provenance.json")
    path = sidecar.write("ab" * 32, "sha256sum /models/qwen4")
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["sha256"] == "ab" * 32
    assert payload["verify_command"] == "sha256sum /models/qwen4"
