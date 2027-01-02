"""Acceptance ledger validation rules and ``acceptance status`` CLI contract.

The ledger is the single source of truth for acceptance status. These tests
pin the rules the controller requires: exactly four status values (no fifth
value such as PARTIAL/SKIP), PASS without evidence rejected, and progress
that never counts NOT_RUN/BLOCKED/FAIL as verified (FINAL_ACCEPTANCE.md:7,
Ruling 17 per-category aggregation).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from optimizer_platform.interfaces.cli import (
    acceptance_status as acceptance_status_module,
)
from optimizer_platform.interfaces.cli.acceptance_status import (
    LEDGER_STATUSES,
    acceptance_status,
    load_acceptance_ledger,
)
from optimizer_platform.interfaces.cli.main import main

REPO_ROOT = Path(__file__).resolve().parents[3]
REPO_LEDGER = REPO_ROOT / "catalog" / "acceptance_ledger.yaml"


def _write(tmp_path: Path, entries: list[dict]) -> Path:
    path = tmp_path / "ledger.yaml"
    path.write_text(yaml.safe_dump(entries, allow_unicode=True), encoding="utf-8")
    return path


def _entry(
    entry_id: str,
    category: str,
    status: str,
    evidence: list[str] | None = None,
    note: str = "",
) -> dict:
    return {
        "id": entry_id,
        "category": category,
        "status": status,
        "evidence": evidence if evidence is not None else [],
        "recorded_at": "2026-12-27",
        "note": note,
    }


def test_pass_requires_evidence(tmp_path: Path) -> None:
    empty_pass = _write(tmp_path, [_entry("X01", "RHA", "PASS")])
    with pytest.raises(ValueError, match="PASS requires non-empty evidence"):
        load_acceptance_ledger(empty_pass)

    with_evidence = _write(
        tmp_path,
        [_entry("X01", "RHA", "PASS", evidence=["tests/e2e/test_executable_cli.py"])],
    )
    assert load_acceptance_ledger(with_evidence)[0]["status"] == "PASS"


@pytest.mark.parametrize("bad_status", ["PARTIAL", "SKIP", "skip", "pass", "DONE", ""])
def test_status_outside_four_values_rejected(tmp_path: Path, bad_status: str) -> None:
    path = _write(tmp_path, [_entry("X01", "RHA", bad_status, evidence=["tests/x.py"])])
    with pytest.raises(ValueError, match="status"):
        load_acceptance_ledger(path)


def test_only_four_values_accepted(tmp_path: Path) -> None:
    assert set(LEDGER_STATUSES) == {"PASS", "FAIL", "BLOCKED", "NOT_RUN"}
    entries = [
        _entry("X01", "O", "PASS", evidence=["tests/x.py"]),
        _entry("X02", "C", "FAIL", evidence=["tests/x.py"]),
        _entry("X03", "P", "BLOCKED"),
        _entry("X04", "RHA", "NOT_RUN"),
    ]
    loaded = load_acceptance_ledger(_write(tmp_path, entries))
    assert [entry["status"] for entry in loaded] == [
        "PASS",
        "FAIL",
        "BLOCKED",
        "NOT_RUN",
    ]


def test_duplicate_id_rejected(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        [_entry("X01", "O", "NOT_RUN"), _entry("X01", "C", "NOT_RUN")],
    )
    with pytest.raises(ValueError, match="duplicate"):
        load_acceptance_ledger(path)


def test_skip_not_counted_as_pass(tmp_path: Path) -> None:
    entries = [
        _entry("O01", "O", "PASS", evidence=["tests/x.py"]),
        _entry("O02", "O", "NOT_RUN"),
        _entry("C01", "C", "BLOCKED"),
        _entry("P01", "P", "FAIL", evidence=["tests/x.py"]),
    ]
    payload = acceptance_status(_write(tmp_path, entries))
    # Only PASS enters the numerator; NOT_RUN/BLOCKED/FAIL do not.
    assert payload["progress"]["release"] == {"passed": 1, "total": 4}


def test_progress_formula() -> None:
    entries = load_acceptance_ledger(REPO_LEDGER)
    progress = acceptance_status(REPO_LEDGER)["progress"]

    def recount(categories: set[str]) -> dict[str, int]:
        scoped = [entry for entry in entries if entry["category"] in categories]
        return {
            "passed": sum(1 for entry in scoped if entry["status"] == "PASS"),
            "total": len(scoped),
        }

    # FINAL_ACCEPTANCE.md:7 formula (verified / total) per category bucket.
    assert progress["RHA"] == recount({"RHA"})
    assert progress["OSS"] == recount({"OSS"})
    assert progress["release"] == recount({"O", "C", "P"})
    # Ledger state after Task 15 (P06 + P15 PASS): 41 complete + A15-contract
    # of 42 RHA entries, optuna/opik of 8 OSS entries, C06 + P01 + P06 + P08
    # + P12 + P13 + P14 + P15 of 33 release. Conscious pin update paired with
    # the ledger change (P06 NOT_RUN -> PASS: separation enforcement +
    # pre-fixed gate parameters evidenced; P15 NOT_RUN -> PASS: H01-H16
    # executor application + applied-surface metadata evidenced; P09/P10/P11
    # NOT_RUN -> BLOCKED approval/resource gates keep the numerator unchanged);
    # the recount assertions above and the 83-entry pin are the real invariants
    # and stay unchanged (never silenced).
    assert progress["RHA"] == {"passed": 41, "total": 42}
    assert progress["OSS"] == {"passed": 2, "total": 8}
    assert progress["release"] == {"passed": 8, "total": 33}
    assert len(entries) == 83


def test_cli_acceptance_status_exits_zero(capsys, monkeypatch) -> None:
    monkeypatch.chdir(REPO_ROOT)
    code = main(["acceptance", "status"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert len(payload["entries"]) == 83
    assert payload["progress"]["OSS"] == {"passed": 2, "total": 8}


def test_cli_acceptance_status_rejects_invalid_ledger(
    tmp_path, capsys, monkeypatch
) -> None:
    bad = _write(tmp_path, [_entry("X01", "O", "PASS")])
    monkeypatch.setattr(acceptance_status_module, "DEFAULT_LEDGER_PATH", bad)
    code = main(["acceptance", "status"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 1
    assert "error" in payload
