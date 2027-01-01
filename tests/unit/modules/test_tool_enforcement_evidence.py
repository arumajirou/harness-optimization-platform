"""RED tests for UATEP v1.2 T-V12-03 sha256-bound evidence emission."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from optimizer_platform.modules.tool_enforcement.evidence import (
    EvidenceRecord,
    EvidenceStore,
)
from optimizer_platform.modules.tool_enforcement.router import RouteDecision


def _decision() -> RouteDecision:
    return RouteDecision(
        category="text_search",
        chosen="rg",
        policy_version="pol-1",
        probed=("rg",),
        used_fallback=False,
    )


def test_record_hash_binds_payload(tmp_path: Path) -> None:
    store = EvidenceStore(tmp_path / "evidence.jsonl")
    rec = store.record(
        decision=_decision(),
        exit_code=0,
        stdout_sha256="a" * 64,
        duration_ms=12.5,
    )
    assert isinstance(rec, EvidenceRecord)
    payload = json.dumps(rec.canonical_payload(), sort_keys=True, separators=(",", ":"))
    import hashlib
    assert rec.record_sha256 == hashlib.sha256(payload.encode()).hexdigest()


def test_append_only_and_reload(tmp_path: Path) -> None:
    path = tmp_path / "evidence.jsonl"
    store = EvidenceStore(path)
    store.record(decision=_decision(), exit_code=0, stdout_sha256="b" * 64, duration_ms=1.0)
    store.record(decision=_decision(), exit_code=1, stdout_sha256="c" * 64, duration_ms=2.0)
    lines = path.read_text().splitlines()
    assert len(lines) == 2
    reloaded = EvidenceStore(path).verify_chain()
    assert reloaded == 2


def test_tamper_detection(tmp_path: Path) -> None:
    path = tmp_path / "evidence.jsonl"
    store = EvidenceStore(path)
    store.record(decision=_decision(), exit_code=0, stdout_sha256="d" * 64, duration_ms=1.0)
    tampered = json.loads(path.read_text())
    tampered["exit_code"] = 99
    path.write_text(json.dumps(tampered) + "\n")
    with pytest.raises(ValueError, match="tamper"):
        EvidenceStore(path).verify_chain()