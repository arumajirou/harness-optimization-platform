"""F03 — v2 acceptance aggregation: per-product C conditions, evidence & CLI reference validation.

The v1 ledger (``catalog/acceptance_ledger.yaml``, 83 rows) stays readable and is
never rewritten. The v2 view re-aggregates the same evidence into the FINAL_ACCEPTANCE
structure: O standalone (8), per-product C conditions (O01–O08 × C01–C10 = 80),
P conditions (15), and the P15 breakdown (H01–H16 = 16). v1's release 8/33 is a
historical value and is never mixed into the v2 numbers.

Pinned invariants (FOLLOWUP_MDD.md §3, FOLLOWUP_TDD.md F03, FINAL_ACCEPTANCE.md):
- the 80 (product, condition) pairs are enumerated uniquely; missing rows are never
  dropped from the denominator;
- C06 is satisfied only by the products with offline evidence (Opik=O02, Optuna=O08)
  → 2/8, overall unmet;
- a PASS is inherited into v2 only after its evidence existence check; the broken
  evidence references are diagnosed as missing and are NOT inherited (no same-name
  auto-adoption, no fabricated restoration target). The pinned inventory is six
  references: the five ``var/runs/full-completion-20261227/*`` logs (var/ is
  gitignored — unverifiable in every checkout) plus P12's machine-local absolute
  reference ``/mnt/e/huggingface/tmp/opencode/fc-soak.log`` recorded by 7123f51.
  The absolute reference resolves only on the recording machine, so CI diagnoses
  all six while that machine diagnoses five. The tests pin the explicit set and
  re-derive it from the ledger independently — never a hardcoded count;
- status is the four-value set only; skip/BLOCKED/NOT_RUN never enter a numerator;
- strict inspection returns non-zero while any required condition is unmet; an
  explicit ``--ledger`` failure is never hidden behind the default path.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import yaml

from optimizer_platform.interfaces.cli.acceptance_status import acceptance_status
from optimizer_platform.interfaces.cli.acceptance_status_v2 import (
    V2_C_CONDITIONS,
    V2_PRODUCTS,
    acceptance_status_v2,
)
from optimizer_platform.interfaces.cli.main import main

REPO_ROOT = Path(__file__).resolve().parents[3]
REPO_LEDGER = REPO_ROOT / "catalog" / "acceptance_ledger.yaml"
CLI_MODULE = "optimizer_platform.interfaces.cli.main"


# --- 参照切れの明示インベントリ（件数ハードコード禁止） ----------------------
# 9124cba で全件確認済み: 壊れた証拠参照は次の 6 件だけであり、7 件目の混入は
# 必ずレビューに掛かる（期待集合との完全一致検査）。
# - var/runs/full-completion-20261227/* は .gitignore の var/ 配下で Git 管理外
#   → 全 checkout で欠落（CI・記録マシンとも）。同名ファイルの自動採用なし。
# - /mnt/e/huggingface/tmp/opencode/fc-soak.log は P12 に 7123f51 が記録した
#   マシンローカルの絶対パス。記録マシンでのみ実在し、CI では常に欠落。
#   よって CI は 6 件、記録マシンは 5 件を診断する — 件数でなく集合を固定する。
EXPECTED_MISSING_REFS: frozenset = frozenset(
    {
        ("P01", "var/runs/full-completion-20261227/p01-clean-install.log"),
        ("P12", "var/runs/full-completion-20261227/soak-20261228.log"),
        ("P12", "/mnt/e/huggingface/tmp/opencode/fc-soak.log"),
        ("P13", "var/runs/full-completion-20261227/runbook-trial.log"),
        ("P14", "var/runs/full-completion-20261227/RUN_LOG.md"),
        ("P15", "var/runs/full-completion-20261227/RUN_LOG.md"),
    }
)
# var/ 参照は Git 管理外なので全環境で必ず欠落。絶対パス 1 件のみ機械依存。
ALWAYS_MISSING_REFS = frozenset(
    ref for ref in EXPECTED_MISSING_REFS if not Path(ref[1]).is_absolute()
)


def _ref_exists(ref_path: str) -> bool:
    candidate = Path(ref_path)
    if not candidate.is_absolute():
        candidate = REPO_ROOT / candidate
    return candidate.exists()


def _ledger_broken_scan() -> set:
    """台帳 YAML を実装（acceptance_status_v2）とは独立に再走査し、
    存在しない証拠参照を (entry_id, path) の集合として返す。"""
    broken: set = set()
    for item in yaml.safe_load(REPO_LEDGER.read_text(encoding="utf-8")):
        for ref in item.get("evidence") or []:
            if isinstance(ref, str) and ref.strip() and not _ref_exists(ref):
                broken.add((item.get("id"), ref))
    return broken


def _v2(ledger: Path = REPO_LEDGER) -> dict:
    return acceptance_status_v2(ledger, repo_root=REPO_ROOT)


# --- 80組の一意列挙 ---------------------------------------------------------


def test_eighty_pairs_are_uniquely_enumerated() -> None:
    payload = _v2()
    c = payload["c"]
    assert c["total"] == 80
    ids = [entry["id"] for entry in c["entries"]]
    assert len(ids) == len(set(ids)) == 80
    pairs = {(entry["product"], entry["condition"]) for entry in c["entries"]}
    assert pairs == {(o, cond) for o in V2_PRODUCTS for cond in V2_C_CONDITIONS}
    # 欠損行を分母から除かない: every condition keeps all 8 products in the denominator.
    for cond in V2_C_CONDITIONS:
        assert c["by_condition"][cond]["total"] == 8


def test_c06_is_two_of_eight_and_overall_unmet() -> None:
    payload = _v2()
    assert payload["c"]["by_condition"]["C06"] == {"passed": 2, "total": 8}
    passed = {
        entry["product"]
        for entry in payload["c"]["entries"]
        if entry["condition"] == "C06" and entry["status"] == "PASS"
    }
    assert passed == {"O02", "O08"}
    # C06 overall is unmet (2/8) → C category is not fully passed.
    assert payload["c"]["passed"] == 2
    assert payload["c"]["total"] == 80


# --- v1 読込と v2 集計の分離 --------------------------------------------------


def test_v1_stays_readable_and_v2_is_separate() -> None:
    v1 = acceptance_status(REPO_LEDGER)
    assert len(v1["entries"]) == 83
    assert v1["progress"]["release"] == {"passed": 8, "total": 33}

    payload = _v2()
    assert payload["schema_version"] == "v2"
    # v1 の release 8/33 は履歴値として記録され、v2 集計に混ぜない。
    assert payload["v1_historical"] == {
        "entries": 83,
        "release": {"passed": 8, "total": 33},
    }
    delta = payload["diagnostics"]["count_delta"]
    assert delta["v1_entries"] == 83
    assert delta["v1_release"] == {"passed": 8, "total": 33}
    # v2 release = O(8) + C(80) + P(15) = 103 条件（C は製品別へ展開）。
    assert delta["v2_release"] == {"passed": 4, "total": 103}
    assert delta["v2_entries"] == 8 + 80 + 15 + 16


def test_o_and_p_progress_use_four_value_statuses() -> None:
    payload = _v2()
    assert payload["o"]["total"] == 8
    assert payload["o"]["passed"] == 0  # O01–O08 はすべて NOT_RUN/BLOCKED（v1）
    assert payload["p"]["total"] == 15
    for entry in payload["p"]["entries"]:
        assert entry["status"] in {"PASS", "FAIL", "BLOCKED", "NOT_RUN"}
    for entry in payload["c"]["entries"]:
        assert entry["status"] in {"PASS", "FAIL", "BLOCKED", "NOT_RUN"}


# --- 参照切れの検出と非継承（明示集合検証・件数ハードコードなし） -------------


def test_broken_references_are_diagnosed_and_not_inherited() -> None:
    payload = _v2()
    missing = payload["diagnostics"]["missing_evidence"]
    actual = {(item["entry_id"], item["path"]) for item in missing}
    # 台帳の独立スキャンと完全一致: 過少報告（黙って消す）も過多報告（捏造）もなし。
    assert actual == _ledger_broken_scan()
    # 明示インベントリ: 既知の 6 件以外は存在しない（7 件目の混入はレビュー必須）。
    assert actual <= EXPECTED_MISSING_REFS
    # var/ の 5 件は Git 管理外なので全環境で診断される。
    assert ALWAYS_MISSING_REFS <= actual
    # 機械依存の可否: 絶対パス参照は実在する記録マシンでのみ集合から外れる。
    assert actual == {ref for ref in EXPECTED_MISSING_REFS if not _ref_exists(ref[1])}
    # 復元表は正直: 検証不能を正直記録（捏造した復元先・同名自動採用なし）。
    for item in missing:
        assert item["diagnosis"] == "missing"
        assert (
            "検証不能" in item["restoration"]
            or "unverifiable" in item["restoration"].lower()
        )

    p_by_id = {entry["id"]: entry for entry in payload["p"]["entries"]}
    for pid in ("P01", "P12", "P13", "P14", "P15"):
        assert p_by_id[pid]["status"] != "PASS", (
            f"{pid} must not inherit a PASS with missing evidence"
        )
        assert p_by_id[pid]["inherited"] is False
    # 証拠がリポジトリ内に揃う PASS のみ継承する。
    assert p_by_id["P06"]["status"] == "PASS" and p_by_id["P06"]["inherited"] is True
    assert p_by_id["P08"]["status"] == "PASS" and p_by_id["P08"]["inherited"] is True
    assert payload["p"]["passed"] == 2


def test_no_same_name_auto_adoption_for_missing_logs(tmp_path: Path) -> None:
    # 同名ファイルを別場所に置いても自動採用されない（復元表は捏造しない）。
    decoy = tmp_path / "RUN_LOG.md"
    decoy.write_text("decoy", encoding="utf-8")
    payload = acceptance_status_v2(REPO_LEDGER, repo_root=REPO_ROOT)
    missing = payload["diagnostics"]["missing_evidence"]
    actual = {(item["entry_id"], item["path"]) for item in missing}
    # decoy は採用されず、診断集合は期待インベントリの現在値と一致（不変）。
    assert actual == {ref for ref in EXPECTED_MISSING_REFS if not _ref_exists(ref[1])}
    assert ("P14", "var/runs/full-completion-20261227/RUN_LOG.md") in actual
    assert ("P15", "var/runs/full-completion-20261227/RUN_LOG.md") in actual
    p_by_id = {entry["id"]: entry for entry in payload["p"]["entries"]}
    assert p_by_id["P14"]["status"] != "PASS"


# --- 欠落・重複・改変・版違いの診断 ------------------------------------------


def test_duplicate_ids_and_version_mismatch_are_diagnosed(tmp_path: Path) -> None:
    entries = [
        {
            "id": "X01",
            "category": "O",
            "status": "NOT_RUN",
            "evidence": [],
            "recorded_at": "2026-12-28",
            "note": "",
        },
        {
            "id": "X01",
            "category": "C",
            "status": "NOT_RUN",
            "evidence": [],
            "recorded_at": "2026-12-28",
            "note": "",
        },
    ]
    path = tmp_path / "dup.yaml"
    path.write_text(yaml.safe_dump(entries, allow_unicode=True), encoding="utf-8")
    diag = acceptance_status_v2(path, repo_root=REPO_ROOT)["diagnostics"]
    assert "X01" in diag["duplicate_ids"]

    versioned = [
        {
            "id": "X01",
            "category": "O",
            "status": "NOT_RUN",
            "evidence": [],
            "recorded_at": "2026-12-28",
            "note": "",
            "schema_version": "v1",
        },
    ]
    vpath = tmp_path / "ver.yaml"
    vpath.write_text(yaml.safe_dump(versioned, allow_unicode=True), encoding="utf-8")
    vdiag = acceptance_status_v2(vpath, repo_root=REPO_ROOT)["diagnostics"]
    assert vdiag["version_mismatch"], (
        "a ledger declaring schema_version v1 is flagged against v2"
    )


def test_alteration_is_reported_honestly_as_unverifiable() -> None:
    diag = _v2()["diagnostics"]
    # v1 台帳は証拠 digest を持たないため改変検証は不能正直記録（捏造しない）。
    assert diag["alterations"]["verifiable"] is False
    assert diag["alterations"]["reason"]


# --- strict 非ゼロと release 可否 -------------------------------------------


def test_release_not_eligible_and_strict_nonzero(monkeypatch) -> None:
    monkeypatch.chdir(REPO_ROOT)
    payload = _v2()
    assert payload["release_eligible"] is False  # 4/103 → experimental
    # 表示の正常終了（0）とリリース可否を分離: strict でのみ非ゼロ。
    assert main(["acceptance", "status-v2"]) == 0
    assert main(["acceptance", "status-v2", "--strict"]) == 1


def test_explicit_ledger_failure_is_not_hidden(tmp_path: Path) -> None:
    bad = tmp_path / "does-not-exist.yaml"
    # 明示パスの失敗を既定値で隠さない: 非ゼロ。
    assert main(["acceptance", "status-v2", "--ledger", str(bad)]) != 0


# --- 別cwd・インストール済みCLIの再現 ----------------------------------------


def test_cli_resolves_bundled_ledger_from_other_cwd(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    code = main(["acceptance", "status-v2"])
    assert code == 0  # 表示は別cwdでも成功（バンドル台帳を解決）


def test_installed_cli_subprocess_from_other_cwd(tmp_path: Path) -> None:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT / "src")
    result = subprocess.run(  # noqa: PLW1510
        [sys.executable, "-m", CLI_MODULE, "acceptance", "status-v2"],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["schema_version"] == "v2"
    assert payload["c"]["total"] == 80
    assert payload["c"]["by_condition"]["C06"] == {"passed": 2, "total": 8}


def test_installed_cli_strict_subprocess_returns_nonzero(tmp_path: Path) -> None:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT / "src")
    result = subprocess.run(  # noqa: PLW1510
        [sys.executable, "-m", CLI_MODULE, "acceptance", "status-v2", "--strict"],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    payload = json.loads(result.stdout)
    assert payload["release_eligible"] is False


def test_c06_inheritance_requires_evidence_existence(tmp_path: Path) -> None:
    """Controller review fix: the C06 path must not inherit a PASS whose
    evidence reference is broken (FOLLOWUP_MDD §3: unverifiable old PASSes
    are never carried into the new aggregation)."""

    raw = yaml.safe_load(REPO_LEDGER.read_text(encoding="utf-8"))
    for entry in raw:
        if entry.get("id") == "optuna":
            entry["evidence"] = ["var/runs/full-completion-20261227/forged.log"]
    ledger = tmp_path / "ledger.yaml"
    ledger.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")

    payload = acceptance_status_v2(ledger, repo_root=REPO_ROOT)
    row = next(e for e in payload["c"]["entries"] if e["id"] == "C06-O08")
    assert row["status"] == "NOT_RUN"
    assert "継承しない" in row["reason"]
    assert payload["c"]["by_condition"]["C06"] == {"passed": 1, "total": 8}
