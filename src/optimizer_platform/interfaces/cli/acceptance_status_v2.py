"""v2 acceptance aggregation — per-product C conditions, evidence & CLI reference validation.

FOLLOWUP_MDD.md §3 (受入の集計契約) re-aggregates the v1 ledger into the FINAL_ACCEPTANCE
structure without rewriting it:

- v1 (``catalog/acceptance_ledger.yaml``, 83 rows) stays readable; its release 8/33 is a
  historical value and is never mixed into the v2 numbers.
- v2 displays separately: O standalone (8), per-product C conditions
  (O01–O08 × C01–C10 = 80), P conditions (15), and the P15 breakdown (H01–H16 = 16).
  RHA and OSS stages are auxiliary display only.
- Each C condition passes overall only when all 8 products pass; missing rows are never
  dropped from the denominator. Status is the four-value set (PASS/FAIL/BLOCKED/NOT_RUN);
  an explicit failure is FAIL, a resource wait is BLOCKED, an untried or under-evidenced
  row is NOT_RUN with a reason.
- A v1 PASS is inherited into v2 only after its evidence existence check. Archived
  ``var/runs`` logs are resolved through an explicit restoration table; when the target is
  not recoverable in this worktree the row is recorded as unverifiable and the old PASS is
  NOT inherited. Same-name file auto-adoption is forbidden and no restoration target is
  fabricated.
- The CLI prefers an explicit ledger and never hides an explicit-path failure behind the
  default; display exit status is separate from release eligibility (strict inspection
  returns non-zero while any required condition is unmet).

This module is SDK/persistence independent (pure stdlib + PyYAML) and reads the ledger
read-only. It deliberately uses its own lenient reader so integrity problems (duplicate
ids, version mismatch) become diagnostics instead of raising, while an unreadable or
explicitly-missing ledger still propagates as an error.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

V2_SCHEMA_VERSION = "v2"

# FINAL_ACCEPTANCE.md: O01–O08 (OSS統合), C01–C10 (各OSS共通チェック),
# P01–P15 (実運用準備), H01–H16 (P15 の内訳).
V2_PRODUCTS = ("O01", "O02", "O03", "O04", "O05", "O06", "O07", "O08")
V2_C_CONDITIONS = ("C01", "C02", "C03", "C04", "C05", "C06", "C07", "C08", "C09", "C10")
V2_P_CONDITIONS = (
    "P01",
    "P02",
    "P03",
    "P04",
    "P05",
    "P06",
    "P07",
    "P08",
    "P09",
    "P10",
    "P11",
    "P12",
    "P13",
    "P14",
    "P15",
)
V2_H_ELEMENTS = tuple(f"H{i:02d}" for i in range(1, 17))  # H01–H16

# O01–O08 ↔ OSS adapter id (catalog/acceptance_ledger.yaml OSS entries).
PRODUCT_ADAPTER = {
    "O01": "strands",
    "O02": "opik",
    "O03": "autoharness",
    "O04": "airbnb-aho",
    "O05": "harness2",
    "O06": "agent-lightning",
    "O07": "cisco-fapo",
    "O08": "optuna",
}

# C06 は「外部環境なしの契約試験＋実パッケージ offline 試験」であり、v1 では
# optuna/opik の offline 契約（OSS エントリ PASS）でのみ充足する。他 C 条件は
# v1 が製品別証拠を record しないため全製品 NOT_RUN。
_PER_PRODUCT_CONDITIONS = {"C06"}

_FOUR_VALUES = ("PASS", "FAIL", "BLOCKED", "NOT_RUN")
_UNVERIFIABLE = (
    "この worktree で検証不能（var/ は Git 管理外・復元先未確定・同名自動採用禁止）"
)


def _module_repo_root() -> Path:
    # src/optimizer_platform/interfaces/cli/<this>.py → repo root (parents[4]).
    return Path(__file__).resolve().parents[4]


def _resolve_ledger(ledger_path: Path | None, repo_root: Path) -> Path:
    return (
        repo_root / "catalog" / "acceptance_ledger.yaml"
        if ledger_path is None
        else ledger_path
    )


def _read_raw(path: Path) -> list[dict[str, Any]]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError(f"{path}: ledger must be a top-level list of entries")  # noqa: TRY004
    return [item for item in raw if isinstance(item, dict)]


def _integrity_scan(
    raw: list[dict[str, Any]],
) -> tuple[list[str], list[dict[str, Any]]]:
    duplicate_ids: list[str] = []
    version_mismatch: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        entry_id = item.get("id")
        if isinstance(entry_id, str):
            if entry_id in seen:
                duplicate_ids.append(entry_id)
            seen.add(entry_id)
        schema_version = item.get("schema_version")
        if schema_version is not None and schema_version != V2_SCHEMA_VERSION:
            version_mismatch.append({"id": entry_id, "schema_version": schema_version})
    return duplicate_ids, version_mismatch


def _evidence_exists(path_str: str, repo_root: Path) -> bool:
    candidate = Path(path_str)
    if not candidate.is_absolute():
        candidate = repo_root / candidate
    return candidate.exists()


def _missing_evidence(
    entries: list[dict[str, Any]], repo_root: Path
) -> list[dict[str, Any]]:
    missing: list[dict[str, Any]] = []
    for entry in entries:
        entry_id = entry.get("id")
        evidence = entry.get("evidence")
        if not isinstance(evidence, list):
            continue
        for path_str in evidence:
            if not isinstance(path_str, str) or not path_str.strip():
                continue
            if not _evidence_exists(path_str, repo_root):
                missing.append(
                    {
                        "entry_id": entry_id,
                        "path": path_str,
                        "diagnosis": "missing",
                        "restoration": _UNVERIFIABLE,
                    }
                )
    return missing


def _inherit_pass(v1_entry: dict[str, Any], repo_root: Path) -> tuple[str, bool, str]:
    """Return (v2_status, inherited, reason) for a v1 entry after the evidence check."""
    v1_status = v1_entry.get("status")
    if v1_status != "PASS":
        return (
            v1_status if v1_status in _FOUR_VALUES else "NOT_RUN",
            False,
            "v1 非PASS（継承対象外）",
        )
    evidence = v1_entry.get("evidence") or []
    missing = [
        p for p in evidence if isinstance(p, str) and not _evidence_exists(p, repo_root)
    ]
    if missing:
        return "NOT_RUN", False, f"証拠参照切れで継承しない: {', '.join(missing)}"
    return "PASS", True, "v1 PASS を証拠実在検査後に継承"


def _category_progress(entries: list[dict[str, Any]], category: str) -> dict[str, int]:
    scoped = [entry for entry in entries if entry.get("category") == category]
    return {
        "passed": sum(1 for entry in scoped if entry.get("status") == "PASS"),
        "total": len(scoped),
    }


def acceptance_status_v2(
    ledger_path: Path | None = None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Aggregate the v1 ledger into the v2 per-product view (read-only).

    ``ledger_path`` defaults to the ledger bundled with the repository (resolved relative
    to this module, so the CLI works from any cwd). ``repo_root`` anchors evidence
    existence checks and defaults to the module's repository root. An unreadable or
    explicitly missing ledger raises (the CLI maps that to a non-zero exit); integrity
    problems (duplicate ids, version mismatch) are returned as diagnostics.
    """
    root = _module_repo_root() if repo_root is None else repo_root
    ledger = _resolve_ledger(ledger_path, root)
    raw = _read_raw(ledger)
    by_id = {entry["id"]: entry for entry in raw if isinstance(entry.get("id"), str)}
    duplicate_ids, version_mismatch = _integrity_scan(raw)

    # --- O standalone (8) ---
    o_entries: list[dict[str, Any]] = []
    for product in V2_PRODUCTS:
        v1_entry = by_id.get(product)
        if v1_entry is None:
            status, reason = "NOT_RUN", "v1 記録なし"
        else:
            status, _inherited, reason = _inherit_pass(v1_entry, root)
        o_entries.append(
            {
                "id": product,
                "status": status,
                "reason": reason,
                "v1_status": (v1_entry or {}).get("status"),
                "evidence": (v1_entry or {}).get("evidence") or [],
            }
        )
    o_passed = sum(1 for entry in o_entries if entry["status"] == "PASS")

    # --- per-product C conditions (80) ---
    c_entries: list[dict[str, Any]] = []
    for condition in V2_C_CONDITIONS:
        for product in V2_PRODUCTS:
            entry_id = f"{condition}-{product}"
            if condition in _PER_PRODUCT_CONDITIONS:
                adapter = PRODUCT_ADAPTER[product]
                oss_entry = by_id.get(adapter)
                if oss_entry is None:
                    status = "NOT_RUN"
                    reason = f"v1 台帳に {adapter} の記録なし"
                    evidence: list = []
                else:
                    # Inherited PASSes must survive the evidence existence
                    # check like every other v1 PASS (MDD §3).
                    status, _inherited, reason = _inherit_pass(oss_entry, root)
                    evidence = oss_entry.get("evidence") or []
            else:
                status = "NOT_RUN"
                reason = f"v1 台帳は {condition} の製品別証拠を record しない"
                evidence = []
            c_entries.append(
                {
                    "id": entry_id,
                    "condition": condition,
                    "product": product,
                    "status": status,
                    "reason": reason,
                    "evidence": evidence,
                }
            )
    c_by_condition = {
        condition: {
            "passed": sum(
                1
                for entry in c_entries
                if entry["condition"] == condition and entry["status"] == "PASS"
            ),
            "total": len(V2_PRODUCTS),
        }
        for condition in V2_C_CONDITIONS
    }
    c_passed = sum(1 for entry in c_entries if entry["status"] == "PASS")

    # --- P conditions (15) with inheritance review ---
    p_entries: list[dict[str, Any]] = []
    for condition in V2_P_CONDITIONS:
        v1_entry = by_id.get(condition)
        if v1_entry is None:
            p_entries.append(
                {
                    "id": condition,
                    "status": "NOT_RUN",
                    "reason": "v1 記録なし",
                    "v1_status": None,
                    "inherited": False,
                    "evidence": [],
                }
            )
            continue
        status, inherited, reason = _inherit_pass(v1_entry, root)
        p_entries.append(
            {
                "id": condition,
                "status": status,
                "reason": reason,
                "v1_status": v1_entry.get("status"),
                "inherited": inherited,
                "evidence": v1_entry.get("evidence") or [],
            }
        )
    p_passed = sum(1 for entry in p_entries if entry["status"] == "PASS")

    # --- P15 breakdown (H01–H16), auxiliary display ---
    h_entries: list[dict[str, Any]] = []
    for element in V2_H_ELEMENTS:
        v1_entry = by_id.get(element)
        if v1_entry is None:
            h_entries.append(
                {
                    "id": element,
                    "status": "NOT_RUN",
                    "evidence": [],
                    "proposal": None,
                    "behavior": None,
                    "independent_evaluation": None,
                    "adoption": None,
                    "inherited": False,
                }
            )
            continue
        status, inherited, _reason = _inherit_pass(v1_entry, root)
        h_entries.append(
            {
                "id": element,
                "status": status,
                "evidence": v1_entry.get("evidence") or [],
                # v1 は提案/独立評価/採否を構造化していない → 捏造せず gap として残す。
                "proposal": None,
                "behavior": v1_entry.get("note"),
                "independent_evaluation": None,
                "adoption": status if inherited else None,
                "inherited": inherited,
            }
        )
    h_passed = sum(1 for entry in h_entries if entry["status"] == "PASS")

    # v1 historical release progress (O/C/P) computed directly for the delta record.
    release_scoped = [
        entry for entry in raw if entry.get("category") in {"O", "C", "P"}
    ]
    v1_release = {
        "passed": sum(1 for entry in release_scoped if entry.get("status") == "PASS"),
        "total": len(release_scoped),
    }

    missing = _missing_evidence(raw, root)
    o_total, c_total, p_total = len(V2_PRODUCTS), len(c_entries), len(V2_P_CONDITIONS)
    v2_release_passed = o_passed + c_passed + p_passed
    v2_release_total = o_total + c_total + p_total
    release_eligible = (
        o_passed == o_total and c_passed == c_total and p_passed == p_total
    )

    return {
        "schema_version": V2_SCHEMA_VERSION,
        "ledger": str(ledger),
        "v1_historical": {
            "entries": len(raw),
            "release": v1_release,
        },
        "o": {"passed": o_passed, "total": o_total, "entries": o_entries},
        "c": {
            "passed": c_passed,
            "total": c_total,
            "by_condition": c_by_condition,
            "entries": c_entries,
        },
        "p": {"passed": p_passed, "total": p_total, "entries": p_entries},
        "h": {"passed": h_passed, "total": len(V2_H_ELEMENTS), "entries": h_entries},
        "auxiliary": {
            "rha": _category_progress(raw, "RHA"),
            "oss": _category_progress(raw, "OSS"),
        },
        "diagnostics": {
            "missing_evidence": missing,
            "duplicate_ids": duplicate_ids,
            "version_mismatch": version_mismatch,
            "alterations": {
                "verifiable": False,
                "reason": "v1 台帳は証拠 digest を record しないため改変検証不能（捏造しない）",
            },
            "count_delta": {
                "v1_entries": len(raw),
                "v2_entries": o_total + c_total + p_total + len(V2_H_ELEMENTS),
                "v1_release": v1_release,
                "v2_release": {"passed": v2_release_passed, "total": v2_release_total},
            },
        },
        "release_eligible": release_eligible,
    }
