"""Acceptance ledger reader: machine-readable single source of truth.

The ledger (``catalog/acceptance_ledger.yaml``) records the FINAL_ACCEPTANCE
release conditions (O/C/P), the 41 RHA items, and the OSS adapter conditions
with exactly four status values (PASS/FAIL/BLOCKED/NOT_RUN). A fifth value is
never introduced: partial achievement is expressed as split entries plus a
note (e.g. ``A15-contract``/``A15-live``), and PASS always carries evidence.

Progress semantics (Ruling 17): RHA and OSS aggregate separately to avoid
scope mixing; the FINAL_ACCEPTANCE.md:7 formula (verified / total required)
applies to the combined release categories (O/C/P). NOT_RUN/BLOCKED/FAIL
never enter a numerator.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

LEDGER_STATUSES = ("PASS", "FAIL", "BLOCKED", "NOT_RUN")
LEDGER_CATEGORIES = ("O", "C", "P", "RHA", "OSS")
RELEASE_CATEGORIES = ("O", "C", "P")
DEFAULT_LEDGER_PATH = Path("catalog/acceptance_ledger.yaml")
_REQUIRED_FIELDS = ("id", "category", "status", "evidence", "recorded_at", "note")


def load_acceptance_ledger(path: Path | None = None) -> list[dict[str, Any]]:
    """Parse and validate the ledger at ``path`` (default: ``DEFAULT_LEDGER_PATH``).

    Raises ``ValueError`` when the file is not a list of entries, a field is
    missing or mistyped, ``status`` is outside the four allowed values,
    ``category`` is outside the five allowed values, ``evidence`` is not a
    list of non-empty path strings, a PASS entry has empty evidence, or an
    ``id`` repeats.
    """
    ledger_path = DEFAULT_LEDGER_PATH if path is None else path
    try:
        raw = yaml.safe_load(ledger_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError(f"{ledger_path}: invalid YAML: {exc}") from exc
    if not isinstance(raw, list):
        raise ValueError(f"{ledger_path}: ledger must be a top-level list of entries")  # noqa: TRY004
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        entry = _validate_entry(item, index)
        if entry["id"] in seen:
            raise ValueError(f"{ledger_path}: duplicate ledger id {entry['id']}")
        seen.add(entry["id"])
        entries.append(entry)
    return entries


def _validate_entry(item: Any, index: int) -> dict[str, Any]:
    where = f"entry #{index}"
    if not isinstance(item, dict):
        raise ValueError(f"{where}: must be a mapping, got {type(item).__name__}")  # noqa: TRY004
    missing = [field for field in _REQUIRED_FIELDS if field not in item]
    if missing:
        raise ValueError(f"{where}: missing fields {missing}")
    entry_id = item["id"]
    if not isinstance(entry_id, str) or not entry_id.strip():
        raise ValueError(f"{where}: id must be a non-empty string")
    where = f"entry {entry_id}"
    category = item["category"]
    if category not in LEDGER_CATEGORIES:
        raise ValueError(
            f"{where}: category {category!r} is not one of {'/'.join(LEDGER_CATEGORIES)}"
        )
    status = item["status"]
    if status not in LEDGER_STATUSES:
        raise ValueError(
            f"{where}: status {status!r} is not one of {'/'.join(LEDGER_STATUSES)}"
        )
    evidence = item["evidence"]
    if not isinstance(evidence, list) or any(
        not isinstance(path, str) or not path.strip() for path in evidence
    ):
        raise ValueError(f"{where}: evidence must be a list of non-empty path strings")
    if status == "PASS" and not evidence:
        raise ValueError(f"{where}: PASS requires non-empty evidence")
    for field in ("recorded_at", "note"):
        if not isinstance(item[field], str):
            raise ValueError(
                f"{where}: {field} must be a string (quote recorded_at dates)"
            )  # noqa: TRY004
    return dict(item)


def _category_progress(
    entries: list[dict[str, Any]], categories: tuple[str, ...]
) -> dict[str, int]:
    scoped = [entry for entry in entries if entry["category"] in categories]
    passed = sum(1 for entry in scoped if entry["status"] == "PASS")
    return {"passed": passed, "total": len(scoped)}


def acceptance_status(path: Path | None = None) -> dict[str, Any]:
    """Return every validated ledger entry plus per-category progress."""
    entries = load_acceptance_ledger(path)
    return {
        "entries": entries,
        "progress": {
            "RHA": _category_progress(entries, ("RHA",)),
            "OSS": _category_progress(entries, ("OSS",)),
            "release": _category_progress(entries, RELEASE_CATEGORIES),
        },
    }
