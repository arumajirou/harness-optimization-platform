"""F17 — 実負荷（fake境界）・回帰復旧と全リリース条件の照合、release manifest.

FOLLOWUP_TDD.md F17（Operations ／ R06 R07 O01–O08 C01–C10 P01–P15）:

- **Given/When** 固定releaseで実負荷計画、停止基準、担当と復旧目標を事前に記録して実行する。
- **Then** 実モデルの昇格・回帰・rollbackと復旧時間、実課題の件数、監視・連絡経路の試行結果を確認。
- **反例** 模擬負荷の代用、欠測、必須skip、世代競合、未承認項目があればexperimentalを維持。
- **証拠** 対象commitのCIとmanifest、全条件の検証結果、実負荷・復旧記録を結び、未達を列挙。

共通の判定: F17は負荷と合否を実行前に確定し、完了した実課題数と評価内のペア数を別に記録する
（``completed_fake_tasks`` と ``evaluation_pairs`` は別フィールド・実課題数は正直 0）。

このファイルは aggregation 試験: 本 run の事前記録ロード計画（``f17-load-plan.json``・実行前に確定）、
fake 境界の CLI ライフサイクル負荷（soak_fake 慣習・基準は弱めない）、registry の世代競合 CAS
（F02 慣習: 敗者は再読込・不昇格）、v2 集約（F03）・catalog stage 更新・lock digest・dev_verify
CI 証拠を結び付けた release manifest を検証する。skip≠PASS。模擬負荷の代用を実負荷（P12）と
報告しない。G1〜G7 未許可の間の release 判定は experimental（FINAL_ACCEPTANCE「証拠とrelease判定」）。
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

from optimizer_platform.contracts.candidate import CandidateVersion
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.events import Event
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore
from optimizer_platform.integrations.models.service_watchdog import (
    ServiceWatchdog,
    WatchTarget,
)
from optimizer_platform.integrations.telemetry.destination_policy import (
    TelemetryDestinationPolicy,
)
from optimizer_platform.integrations.telemetry.opik import OpikEventSink, TelemetryError
from optimizer_platform.interfaces.cli.acceptance_status_v2 import acceptance_status_v2
from optimizer_platform.interfaces.cli.main import main as cli_main
from optimizer_platform.modules.operations.release_manifest import (
    LoadPlan,
    LoadPlanError,
    build_release_manifest,
    load_load_plan,
    plan_violations,
    release_decision,
    unmet_items,
)
from optimizer_platform.modules.registry.domain import PromotionConflict

REPO_ROOT = Path(__file__).resolve().parents[2]
RUN_DIR = REPO_ROOT / "var" / "runs" / "acceptance-followup-20261228"
PLAN_PATH = (
    Path(__file__).resolve().parents[1] / "fixtures" / "release" / "f17-load-plan.json"
)
LEDGER = REPO_ROOT / "catalog" / "acceptance_ledger.yaml"
CATALOG = REPO_ROOT / "catalog" / "oss_adapters.yaml"
LOCK = REPO_ROOT / "uv.lock"
DEV_VERIFY_EVIDENCE = RUN_DIR / "f17-dev-verify.json"

# 参照切れの明示インベントリ — tests/unit/interfaces/test_acceptance_status_v2.py
# の EXPECTED_MISSING_REFS と同期必須（件数でなく集合を固定する）。
# 5 件は .gitignore の var/ 配下（全 checkout で欠落）、1 件は P12 に 7123f51 が
# 記録したマシンローカル絶対パス（記録マシンでのみ実在、CI では欠落）。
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


def _ref_exists(ref_path: str) -> bool:
    candidate = Path(ref_path)
    if not candidate.is_absolute():
        candidate = REPO_ROOT / candidate
    return candidate.exists()


BASE_COMMIT = "7ebde5e6e6af397fbea2a4916d605bf176b921a1"  # F16完了 HEAD（SHA追跡表）
# 2027-01-01: refreshed for the main-union merge (d13a6db): uv.lock gained exactly
# { name = "pydantic" } + { name = "pydantic", specifier = ">=2" } (main's pyproject);
# prior digest 626518e... was the cb47c9e lock; `uv lock --check --offline` exit 0.
# 2027-01-02: refreshed for the full-merge sync (main 2d68dde, PRs #66/#67/#69 merged):
# uv.lock is the git auto-merge union (main's dev/qa packages added, zero removals);
# `uv lock --check` exit 0; prior digest 01bd092... was the 83daafa lock.
LOCK_EXPECTED_DIGEST = (
    "704744b40453c01f3677b5dad2099f700483d52a11790075310814144cca134b"
)
TERMINAL_STATUSES = {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED"}

# controller 記入の SHA 追跡表（.superpowers/sdd/FOLLOWUP_PLAN/f17-sha-tracking.md 転載・
# Git 管理外。機械可読のアンカーは commit SHA 側（Git 管理））。
SHA_TRACKING: tuple[tuple[str, str, str], ...] = (
    ("F01", "582d517", "500p/4s"),
    ("F02", "23b4023", "536p/5s"),
    ("F03", "b5e9aeb+a0dc277", "550p/5s"),
    ("F04", "b633553", "558p/5s"),
    ("F05", "f25a0f6", "571p/5s"),
    ("F06", "cd54866", "582p/5s"),
    ("F07", "a07f927", "592p/5s"),
    ("F08", "d87188a", "601p/9s"),
    ("F09", "51173ea", "609p/11s"),
    ("F10", "73b6846", "622p/11s"),
    ("F11", "8c0f9e2", "639p/11s"),
    ("F12", "889bd05", "648p/11s"),
    ("F13", "c46ff2d", "655p/11s"),
    ("F14", "4b13b61", "663p/11s"),
    ("F15", "7c13318", "672p/11s"),
    ("F16", "7ebde5e", "681p/11s"),
)

# docs/operations/APPROVAL_GATES.md の G1〜G7（controller 追記: 全 NOT_RUN）。
GATES: tuple[dict[str, Any], ...] = (
    {
        "id": "G1",
        "status": "NOT_RUN",
        "affects": ["A15-live", "optuna", "opik", "O08", "P03", "P09"],
    },
    {
        "id": "G2",
        "status": "NOT_RUN",
        "affects": ["A15-live", "opik", "autoharness", "airbnb-aho", "cisco-fapo"],
    },
    {"id": "G3", "status": "NOT_RUN", "affects": ["O06", "agent-lightning"]},
    {"id": "G4", "status": "NOT_RUN", "affects": ["P04", "H12"]},
    {
        "id": "G5",
        "status": "NOT_RUN",
        "affects": ["A15-live", "optuna", "airbnb-aho", "cisco-fapo", "P09"],
    },
    {"id": "G6", "status": "NOT_RUN", "affects": ["P10"]},
    {"id": "G7", "status": "NOT_RUN", "affects": ["P11"]},
)

# 実SDK側・live側の未達一覧（各 bridge 報告の正直記録・引用元付き）。
EXTRA_UNMET: tuple[dict[str, Any], ...] = (
    {
        "id": "P09-real-model",
        "kind": "not_run",
        "reason": "実モデルの昇格・回帰・rollback と復旧時間は NOT_RUN（F17 は fake 境界側のみ実測）; G1/G5",
        "evidence": "var/runs/acceptance-followup-20261228/f17-report.md",
    },
    {
        "id": "P12-real-load",
        "kind": "not_run",
        "reason": "実負荷 soak（例: 24時間/100実task）は NOT_RUN; fake 練習を real load と報告しない; G1/G3/G6",
        "evidence": "var/runs/acceptance-followup-20261228/f17-load-plan.json",
    },
    {
        "id": "P13-real-contact",
        "kind": "not_run",
        "reason": "実連絡先・実サーバは未許可 → NOT_RUN（監視/連絡経路は offline 試行のみ）",
        "evidence": "var/runs/acceptance-followup-20261228/f17-report.md",
    },
    {
        "id": "O06-real-training",
        "kind": "blocked",
        "reason": "実学習 BLOCKED: G3 GPU/dataset/費用・実行許可/資源上限 未承認・install_command null",
        "evidence": "var/runs/acceptance-followup-20261228/f16-report.md",
    },
    {
        "id": "strands-live",
        "kind": "not_run",
        "reason": "strands 実接続 smoke（C07）NOT_RUN: G1/G5/G7 未許可",
        "evidence": "var/runs/acceptance-followup-20261228/f08-report.md",
    },
    {
        "id": "harness2-real-sdk",
        "kind": "not_run",
        "reason": "harness2 実SDK（C02/C03/C07 実側）NOT_RUN: install 未検証・executor/benchmark 依存未検証",
        "evidence": "var/runs/acceptance-followup-20261228/f12-report.md",
    },
    {
        "id": "autoharness-real-sdk",
        "kind": "not_run",
        "reason": "autoharness 実SDK（C02/C03/C07 実側）NOT_RUN: workspace/benchmark/credentials 未解決",
        "evidence": "var/runs/acceptance-followup-20261228/f13-report.md",
    },
    {
        "id": "airbnb-aho-real-sdk",
        "kind": "not_run",
        "reason": "airbnb-aho 実SDK（C02/C03/C07 実側）NOT_RUN: datasets/credentials 未解決",
        "evidence": "var/runs/acceptance-followup-20261228/f14-report.md",
    },
    {
        "id": "cisco-fapo-real-sdk",
        "kind": "not_run",
        "reason": "cisco-fapo 実SDK（C02/C03/C07 実側）NOT_RUN: tenant/credentials/dataset 未解決",
        "evidence": "var/runs/acceptance-followup-20261228/f15-report.md",
    },
    {
        "id": "opik-live",
        "kind": "not_run",
        "reason": "opik live server/credentials（I3/I4・C07）NOT_RUN: G1/G2 未許可",
        "evidence": "var/runs/acceptance-followup-20261228/f09-report.md",
    },
    {
        "id": "optuna-live",
        "kind": "not_run",
        "reason": "optuna live I3（C07）NOT_RUN: G1/G5 未許可",
        "evidence": "catalog/oss_adapters.yaml",
    },
    {
        "id": "strands-runtime-factory",
        "kind": "not_run",
        "reason": "runtime._optimizer factory の strands 配線は未実施（f08 未解決事項・CLI 直接経路は controller 判断）",
        "evidence": "var/runs/acceptance-followup-20261228/f08-report.md",
    },
)

# F16時点の skip 内訳（SHA追跡表: 全て既存宣言的 importorskip・skip≠PASS）。
SKIP_BREAKDOWN = {"optuna": 4, "opik": 2, "opik_optimizer": 1, "strands": 4}


# --------------------------------------------------------------------------
# evidence collection (F17_EVIDENCE_PATH / F17_MANIFEST_PATH; serial, atomic)
# --------------------------------------------------------------------------

_EVIDENCE_PATH = os.environ.get("F17_EVIDENCE_PATH")
_MANIFEST_PATH = os.environ.get("F17_MANIFEST_PATH")
_EVIDENCE: dict[str, Any] = {}


def _record(key: str, value: Any) -> None:
    _EVIDENCE[key] = value
    if not _EVIDENCE_PATH:
        return
    path = Path(_EVIDENCE_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(_EVIDENCE, indent=2, ensure_ascii=False, sort_keys=True))
    os.replace(tmp, path)


def _write_manifest(manifest: dict[str, Any]) -> None:
    if not _MANIFEST_PATH:
        return
    path = Path(_MANIFEST_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(manifest, indent=2, ensure_ascii=False, sort_keys=True))
    os.replace(tmp, path)


# --------------------------------------------------------------------------
# fake boundary load (soak_fake 慣習: CLI lifecycle + SqliteStore + FakeRunner)
# --------------------------------------------------------------------------


def _cli(db: Path, *argv: str) -> tuple[int, dict[str, Any]]:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = cli_main(["--db", str(db), *argv])
    text = buffer.getvalue().strip()
    return code, (json.loads(text) if text else {})


def _plan() -> LoadPlan:
    if not PLAN_PATH.exists():
        pytest.fail(
            f"事前記録ロード計画が欠落: {PLAN_PATH}（F17 は負荷と合否を実行前に確定する）"
        )
    return load_load_plan(PLAN_PATH)


def _create_args(
    experiment_id: str, plan: LoadPlan, candidate_quality: float
) -> list[str]:
    gate = plan.quality_gate
    return [
        "experiment",
        "create",
        "--id",
        experiment_id,
        "--sample-count",
        str(plan.load["task_count"]),
        "--baseline-quality",
        str(gate["baseline_quality"]),
        "--candidate-quality",
        str(candidate_quality),
        "--floor",
        str(gate["floor"]),
        "--min-samples",
        str(gate["min_samples"]),
        "--budget",
        str(plan.load["budget_limit_micro_usd"]),
    ]


_LOAD_CACHE: dict[str, Any] | None = None


def _load_execution() -> dict[str, Any]:
    """Fake 境界負荷を1回実行: 昇格（CAS）→回帰検出→rollback（RTO 計測）。"""
    global _LOAD_CACHE
    if _LOAD_CACHE is not None:
        return _LOAD_CACHE
    plan = _plan()
    violations: list[str] = []
    with tempfile.TemporaryDirectory(prefix="f17-release-") as directory:
        db = Path(directory) / "f17.sqlite"
        store = SqliteStore(db)
        try:
            code, _ = _cli(
                db,
                *_create_args("f17-main", plan, plan.quality_gate["candidate_quality"]),
            )
            if code != 0:
                violations.append(f"create f17-main exit {code}")
            spec = store.get_experiment("f17-main")
            assert spec is not None
            baseline_hash = spec["baseline_hash"]
            candidate_hash = spec["candidate_hash"]
            if store.active() is None:
                # baseline を初期 active としてseed（soak 慣習: rollback  targets）
                store.promote(
                    baseline_hash, baseline_hash, store.load_deployment().generation
                )
            _code_m, payload_m = _cli(db, "experiment", "run", "--id", "f17-main")
            if payload_m.get("gate") != "PASS":
                violations.append(f"main gate {payload_m.get('gate')} != PASS")
            if not payload_m.get("promoted"):
                violations.append("main experiment not promoted (R06)")
            after_promote = store.load_deployment()
            if store.active() != candidate_hash:
                violations.append(f"active {store.active()} != candidate after promote")

            # 回帰制御（R07 検出側）: 劣る候補は gate FAIL・昇格しない
            code_g, _ = _cli(db, *_create_args("f17-regress", plan, 0.5))
            if code_g != 0:
                violations.append(f"create f17-regress exit {code_g}")
            _code_r, payload_r = _cli(db, "experiment", "run", "--id", "f17-regress")
            if payload_r.get("gate") == "PASS" or payload_r.get("promoted"):
                violations.append("regression candidate passed/promoted")
            if store.active() != candidate_hash:
                violations.append("active changed after regression run")

            # rollback 復旧（RTO 計測）: expected_generation CAS → 再読込 → baseline 復元確認
            started = time.monotonic()
            store.rollback(expected_generation=after_promote.generation)
            reloaded = store.load_deployment()
            recovery_seconds = time.monotonic() - started
            recovery_ok = reloaded.active_hash == baseline_hash
            if not recovery_ok:
                violations.append(f"rollback active {reloaded.active_hash} != baseline")

            trials = store.list_trials("f17-main")
            non_terminal = [
                t["trial_id"] for t in trials if t["status"] not in TERMINAL_STATUSES
            ]
            if non_terminal:
                violations.append(f"non-terminal trials: {non_terminal}")
            # 完了した課題数 = 完了した fake タスク結果数（trials はライフサイクル単位・
            # soak 慣習: paired_outcomes が課題表現。混同しない）。
            completed_tasks = len(spec["paired_outcomes"])
            if completed_tasks != plan.load["task_count"]:
                violations.append(
                    f"plan_mismatch: completed fake tasks {completed_tasks}"
                )
            budget = store.budget_snapshot("f17-main")
            limit = plan.load["budget_limit_micro_usd"]
            if budget["settled_total"] > limit or budget["open_total"] > limit:
                violations.append("budget limit exceeded")
        finally:
            store.close()

    race = _race_counterexample()
    if race["unresolved"]:
        violations.append("generation race unresolved")

    execution = {
        "task_count": plan.load["task_count"],
        "completed_fake_tasks": len(spec["paired_outcomes"]),
        "evaluation_pairs": len(spec["paired_outcomes"]),
        "lifecycle_trials": len(trials),
        "real_tasks_completed": 0,  # 正直記録: 実課題側は NOT_RUN（模擬の代用報告なし）
        "settled_total_micro_usd": budget["settled_total"],
        "open_total_micro_usd": budget["open_total"],
        "non_terminal_trials": len(non_terminal),
        "recovery_seconds": round(recovery_seconds, 6),
        "recovery_restored_baseline": recovery_ok,
        "races_unresolved": race["unresolved"],
        "stop_criteria_violations": violations,
    }
    _record(
        "load_plan",
        {
            "schema_version": plan.schema_version,
            "task_count": plan.load["task_count"],
            "budget_limit_micro_usd": plan.load["budget_limit_micro_usd"],
            "target_rto_seconds": plan.recovery["target_rto_seconds"],
            "stop_criteria": plan.stop_criteria,
            "roles": plan.roles,
            "scope": plan.scope,
        },
    )
    _record("load_execution", execution)
    _record("generation_race", race)
    _LOAD_CACHE = execution
    return execution


_RACE_CACHE: dict[str, Any] | None = None


def _race_counterexample() -> dict[str, Any]:
    """世代競合反例（F02 CAS 慣習）: 同時昇格の敗者は再読込し不昇格。"""
    global _RACE_CACHE
    if _RACE_CACHE is not None:
        return _RACE_CACHE
    with tempfile.TemporaryDirectory(prefix="f17-race-") as directory:
        db = Path(directory) / "race.sqlite"
        first = SqliteStore(db)
        second = SqliteStore(db)
        try:
            one = CandidateVersion(config={"model_ref": "one"})
            two = CandidateVersion(config={"model_ref": "two"})
            first.register(one)
            first.register(two)
            for version in (one, two):
                first.save_evaluation(
                    "f17-cas",
                    version.hash,
                    EvaluationReport(
                        gate_status="PASS",
                        candidate_hash=version.hash,
                        evidence_id="evidence-f17",
                        task_revision="r1",
                        environment_revision="env-1",
                    ),
                )
            errors: list[PromotionConflict] = []

            def promote(store: SqliteStore, version: CandidateVersion) -> None:
                try:
                    store.promote(version.hash, version.hash, 0)
                except PromotionConflict as exc:
                    errors.append(exc)

            threads = [
                threading.Thread(target=promote, args=(store, version))
                for store, version in ((first, one), (second, two))
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

            deployment = first.load_deployment()
            winner_hash = deployment.active_hash
            loser_hash = two.hash if winner_hash == one.hash else one.hash
            # 敗者は再読込（F02: expected_generation 不一致→再読込・不昇格）
            reloaded = second.load_deployment()
            unresolved = (
                0
                if (
                    len(errors) == 1
                    and deployment.generation == 1
                    and reloaded.generation == 1
                    and winner_hash in (one.hash, two.hash)
                    and reloaded.active_hash == winner_hash
                )
                else 1
            )
            result = {
                "conflicts": len(errors),
                "winner_generation": deployment.generation,
                "winner_active": winner_hash,
                "loser_candidate_active": reloaded.active_hash == loser_hash,
                "loser_reloaded_generation": reloaded.generation,
                "unresolved": unresolved,
            }
        finally:
            first.close()
            second.close()
    _RACE_CACHE = result
    return result


# --------------------------------------------------------------------------
# catalog / CI / manifest helpers
# --------------------------------------------------------------------------


def _catalog_stage_updates() -> list[dict[str, Any]]:
    raw = yaml.safe_load(CATALOG.read_text(encoding="utf-8"))
    updates = []
    for candidate in raw["candidates"]:
        history = candidate.get("stage_history")
        if not history:
            continue
        updates.append(
            {
                "adapter": candidate["id"],
                "from_stage": history[-1]["integration_stage"],
                "to_stage": candidate["integration_stage"],
                "status": candidate["status"],
                "stage_updated_at": candidate.get("stage_updated_at"),
                "stage_evidence": candidate.get("stage_evidence") or [],
            }
        )
    return updates


def _ci_evidence() -> dict[str, Any] | None:
    if not DEV_VERIFY_EVIDENCE.exists():
        return None
    raw = json.loads(DEV_VERIFY_EVIDENCE.read_text(encoding="utf-8"))
    return {
        "path": str(DEV_VERIFY_EVIDENCE.relative_to(REPO_ROOT)),
        "overall_exit": raw.get("overall_exit"),
        "verdicts": {
            name: entry.get("verdict")
            for name, entry in (raw.get("checks") or {}).items()
        },
    }


def _manifest_inputs() -> tuple[
    dict[str, Any], dict[str, Any], list[dict[str, Any]], Any
]:
    v2 = acceptance_status_v2(LEDGER, repo_root=REPO_ROOT)
    lock_digest = hashlib.sha256(LOCK.read_bytes()).hexdigest()
    unmet = unmet_items(v2, GATES, EXTRA_UNMET)
    monitoring = {
        "watchdog": {"passes": 3, "restarts_recorded": 1, "real_service": "NOT_RUN"},
        "telemetry": {
            "events_sent": 1,
            "deduplicated": 1,
            "redacted": True,
            "external_destination_refused": True,
            "real_contact": "NOT_RUN",
        },
    }
    return (
        v2,
        {"lock_digest": lock_digest, "monitoring": monitoring},
        unmet,
        v2["diagnostics"]["missing_evidence"],
    )


# --------------------------------------------------------------------------
# 1. 事前記録ロード計画（実行前に確定・schema 検証）
# --------------------------------------------------------------------------


def test_load_plan_is_pre_recorded_and_schema_valid() -> None:
    plan = _plan()
    assert plan.recorded_before_execution is True
    assert plan.load["task_count"] > 0
    assert plan.load["budget_limit_micro_usd"] > 0
    assert plan.recovery["target_rto_seconds"] > 0
    assert plan.stop_criteria
    assert {"operator", "implementer", "reviewer"} <= set(plan.roles)
    assert plan.load["backend"].startswith("fake")
    # 反例: 実行後の勝手な変更（recorded_before_execution=false）や項目欠落は schema 拒否
    tampered = json.loads(PLAN_PATH.read_text(encoding="utf-8"))
    tampered["recorded_before_execution"] = False
    with tempfile.TemporaryDirectory(prefix="f17-plan-") as directory:
        path = Path(directory) / "plan.json"
        path.write_text(json.dumps(tampered), encoding="utf-8")
        with pytest.raises(LoadPlanError):
            load_load_plan(path)
        dropped = json.loads(PLAN_PATH.read_text(encoding="utf-8"))
        dropped["load"].pop("task_count")
        path.write_text(json.dumps(dropped), encoding="utf-8")
        with pytest.raises(LoadPlanError):
            load_load_plan(path)
    _record("load_plan_schema", {"valid": True, "tamper_rejected": True})


# --------------------------------------------------------------------------
# 2. fake 境界負荷: 昇格（CAS）→回帰検出→rollback→復旧時間（RTO 内）
# --------------------------------------------------------------------------


def test_fake_boundary_load_promotes_detects_regression_rolls_back_within_rto() -> None:
    plan = _plan()
    execution = _load_execution()
    assert execution["stop_criteria_violations"] == []
    assert execution["recovery_restored_baseline"] is True
    assert execution["recovery_seconds"] <= plan.recovery["target_rto_seconds"]
    _record(
        "recovery",
        {
            "recovery_seconds": execution["recovery_seconds"],
            "target_rto_seconds": plan.recovery["target_rto_seconds"],
            "restored_baseline": execution["recovery_restored_baseline"],
            "note": "fake 境界計測（R07/P09 offline 側）。実モデル復旧時間は NOT_RUN",
        },
    )


# --------------------------------------------------------------------------
# 3. 事前記録との一致 + 完了課題数/評価内ペア数の別記録（共通の判定）
# --------------------------------------------------------------------------


def test_execution_matches_pre_recorded_plan_and_counts_are_separate() -> None:
    plan = _plan()
    execution = _load_execution()
    assert plan_violations(plan, execution) == []
    assert execution["completed_fake_tasks"] == plan.load["task_count"]
    assert execution["settled_total_micro_usd"] <= plan.load["budget_limit_micro_usd"]
    # 完了した課題数と評価内ペア数は別フィールド（共通の判定: 混同しない）
    assert execution["evaluation_pairs"] == plan.load["task_count"]
    assert execution["real_tasks_completed"] == 0
    _record(
        "counts",
        {
            "completed_fake_tasks": execution["completed_fake_tasks"],
            "evaluation_pairs": execution["evaluation_pairs"],
            "real_tasks_completed": execution["real_tasks_completed"],
        },
    )


# --------------------------------------------------------------------------
# 4. 世代競合反例: 同時昇格の敗者は再読込・不昇格（F02 CAS 慣習）
# --------------------------------------------------------------------------


def test_generation_race_loser_reloads_and_does_not_promote() -> None:
    race = _race_counterexample()
    assert race["conflicts"] == 1
    assert race["winner_generation"] == 1
    assert race["loser_reloaded_generation"] == 1
    assert race["loser_candidate_active"] is False
    assert race["unresolved"] == 0


# --------------------------------------------------------------------------
# 5. 監視・連絡経路の試行（offline・実連絡先/実サーバは NOT_RUN 正直記録）
# --------------------------------------------------------------------------


def test_monitoring_and_contact_path_trials_are_recorded_real_contact_not_run(
    tmp_path: Path,
) -> None:
    # 監視: ServiceWatchdog（probe/start 注入 fake・実プロセス操作なし・G6 NOT_RUN）
    state_dir = tmp_path / "watch-state"
    starts: list[tuple[str, ...]] = []
    probe_state = {"up": False}
    watchdog = ServiceWatchdog(
        state_dir,
        [
            WatchTarget(
                name="f17-router",
                health_url="http://127.0.0.1:1/health",
                start_command=("f17-fake-start",),
            )
        ],
        probe=lambda url: probe_state["up"],
        start=lambda command: starts.append(tuple(command)),
        is_active=lambda unit: True,
    )
    first = watchdog.check_once()
    probe_state["up"] = True
    second = watchdog.check_once()
    watchdog.intentional_stop("f17-router")
    third = watchdog.check_once()
    assert first == {"f17-router": "restarted"}
    assert starts == [("f17-fake-start",)]
    assert second == {"f17-router": "healthy"}
    assert third == {"f17-router": "intentional_stop"}

    # 連絡: OpikEventSink loopback fake client（redaction・dedup・許可外宛先は送信前拒否）
    class _FakeTrace:
        def __init__(self, client: _FakeClient, kwargs: dict) -> None:
            self.client = client
            self.kwargs = kwargs

        def end(self, **kwargs: Any) -> None:
            self.client.ended.append((self.kwargs, kwargs))

    class _FakeClient:
        def __init__(self) -> None:
            self.calls: list[dict] = []
            self.ended: list[tuple] = []
            self.flush_count = 0

        def trace(self, **kwargs: Any) -> _FakeTrace:
            self.calls.append(kwargs)
            return _FakeTrace(self, kwargs)

        def flush(self, timeout: int | None = None) -> bool:
            self.flush_count += 1
            return True

    client = _FakeClient()
    sink = OpikEventSink(
        client=client,
        project_name="f17-release",
        host="http://127.0.0.1:9",
        destination_policy=TelemetryDestinationPolicy.local_only(),
    )
    event = Event(
        event_id="f17-event-1",
        experiment_id="f17-main",
        kind="trial_finished",
        payload={"api_key": "do-not-send", "ok": 1},
    )
    assert sink.append(event) is True
    assert sink.append(event) is False  # dedup: 同一 event ID は再送しない
    payload = client.calls[0]["input"]["payload"]
    assert payload["api_key"] == "[REDACTED]"
    assert payload["ok"] == 1

    external = OpikEventSink(
        client=_FakeClient(),
        host="https://telemetry.example.invalid",
        destination_policy=TelemetryDestinationPolicy.local_only(),
    )
    with pytest.raises(TelemetryError):
        external.append(event)  # 許可外宛先は通信開始前に拒否（fail-closed）

    _record(
        "monitoring",
        {
            "watchdog": {
                "pass_results": [first, second, third],
                "starts_recorded": len(starts),
                "real_service": "NOT_RUN",
                "real_process_ops": "NOT_RUN (G6)",
            },
            "telemetry": {
                "sent": 1,
                "deduplicated": 1,
                "redacted": True,
                "external_refused_before_send": True,
                "real_contact": "NOT_RUN",
            },
        },
    )


# --------------------------------------------------------------------------
# 6. release manifest: 対象commit CI・lock digest・v2 集約・catalog・未達一覧
# --------------------------------------------------------------------------


def test_release_manifest_aggregates_v2_catalog_lock_and_unmet() -> None:
    v2, extra, unmet, missing = _manifest_inputs()
    catalog_updates = _catalog_stage_updates()
    lock_digest = extra["lock_digest"]
    ci = _ci_evidence()
    manifest = build_release_manifest(
        repo_root=REPO_ROOT,
        head_commit=BASE_COMMIT,
        base_commit=BASE_COMMIT,
        sha_tracking=SHA_TRACKING,
        v2=v2,
        catalog_updates=catalog_updates,
        gates=GATES,
        lock_digest=lock_digest,
        expected_lock_digest=LOCK_EXPECTED_DIGEST,
        load_plan=_plan().to_dict(),
        load_execution=_load_execution(),
        monitoring=extra["monitoring"],
        ci_evidence=ci,
        unmet=unmet,
        skip_breakdown=SKIP_BREAKDOWN,
    )
    _write_manifest(manifest)

    # v2 数値（F03 集約を再利用・捏造しない）: O 0/8・C 2/80・P 2/15・release 4/103
    assert manifest["acceptance_v2"]["o"] == {"passed": 0, "total": 8}
    assert manifest["acceptance_v2"]["c"] == {"passed": 2, "total": 80}
    assert manifest["acceptance_v2"]["c06"] == {
        "passed": 2,
        "total": 8,
        "products": ["O02", "O08"],
    }
    assert manifest["acceptance_v2"]["p"] == {"passed": 2, "total": 15}
    assert manifest["acceptance_v2"]["release"] == {"passed": 4, "total": 103}
    assert manifest["acceptance_v2"]["v1_historical"] == {
        "entries": 83,
        "release": {"passed": 8, "total": 33},
    }
    # C06 v1 PASS 反映（optuna/opik の offline 契約・v1 履歴は消さない）
    assert manifest["c06_reflection"]["v1_status"] == "PASS"
    assert manifest["c06_reflection"]["evidence"]  # 根拠参照あり

    # lock digest（uv.lock 不変・全系列一致値）
    assert manifest["lock"] == {
        "path": "uv.lock",
        "digest": lock_digest,
        "expected_digest": LOCK_EXPECTED_DIGEST,
        "unchanged": lock_digest == LOCK_EXPECTED_DIGEST,
    }
    assert manifest["lock"]["unchanged"] is True

    # catalog stage 更新（履歴＋根拠SHA＋証拠ファイル参照・機械可読）
    by_adapter = {item["adapter"]: item for item in catalog_updates}
    assert by_adapter["strands"]["from_stage"] == "I0"
    assert by_adapter["strands"]["to_stage"] == "I2"
    for adapter in (
        "harness2",
        "autoharness",
        "airbnb-aho",
        "cisco-fapo",
        "agent-lightning",
    ):
        assert by_adapter[adapter]["from_stage"] == "I0"
        assert by_adapter[adapter]["to_stage"] == "I1"
    for item in catalog_updates:
        assert item["stage_evidence"], f"{item['adapter']}: stage 根拠が空"
        for ref in item["stage_evidence"]:
            assert ref.get("commit") and ref.get("report")
            assert ref.get("git_tracked") is False  # var/ は Git 管理外（正直フラグ）
    assert manifest["catalog_stage_updates"] == catalog_updates

    # 未達一覧: ゲート7件＋参照切れ（明示インベントリ・件数ハードコードなし）
    # ＋非継承＋実SDK/live側
    unmet_ids = {item["id"] for item in manifest["unmet"]}
    assert {f"gate-{g['id']}" for g in GATES} <= unmet_ids
    # 参照切れは tests/unit/interfaces/test_acceptance_status_v2.py の
    # EXPECTED_MISSING_REFS と同一の 6 件インベントリ（同期必須）。CI では 6 件、
    # マシンローカルの絶対パスが実在する記録マシンでは 5 件診断される。
    assert {(item["entry_id"], item["path"]) for item in missing} <= (
        EXPECTED_MISSING_REFS
    )
    assert {ref for ref in EXPECTED_MISSING_REFS if not _ref_exists(ref[1])} <= {
        (item["entry_id"], item["path"]) for item in missing
    }
    broken_refs = [item for item in manifest["unmet"] if item["kind"] == "broken_ref"]
    assert len(broken_refs) == len(missing)
    assert {item["id"] for item in broken_refs} == {
        f"broken-ref:{item['path']}" for item in missing
    }
    assert {item["id"] for item in unmet if item["kind"] == "not_inherited"} == {
        "P01",
        "P12",
        "P13",
        "P14",
        "P15",
    }
    assert "O06-real-training" in unmet_ids
    for item in manifest["unmet"]:
        assert item.get("reason"), "未達行は理由必須"

    # CI 証拠: 存在すれば verdicts・欠ければ正直に未達として列挙（捏造しない）
    if ci is not None:
        assert manifest["ci"]["verdicts"] == ci["verdicts"]
        assert "ci-missing" not in unmet_ids
    else:
        assert manifest["ci"]["verdicts"] is None
        assert "ci-missing" in unmet_ids

    # skip≠PASS: skip 内訳は「未合格」として記録（分子に入れない）
    assert manifest["skip_policy"] == {
        "skipped": sum(SKIP_BREAKDOWN.values()),
        "breakdown": SKIP_BREAKDOWN,
        "counted_as_pass": False,
    }
    assert manifest["release_decision"] == "experimental"
    _record(
        "manifest",
        {
            "release_decision": manifest["release_decision"],
            "release": manifest["acceptance_v2"]["release"],
            "unmet_count": len(manifest["unmet"]),
            "ci_present": ci is not None,
            "catalog_updates": sorted(by_adapter),
        },
    )


# --------------------------------------------------------------------------
# 7. release 判定: experimental 既定・skip≠PASS・判定関数の反例
# --------------------------------------------------------------------------


def test_release_decision_is_experimental_and_skip_never_counts_as_pass() -> None:
    v2 = acceptance_status_v2(LEDGER, repo_root=REPO_ROOT)
    unmet = unmet_items(v2, GATES, EXTRA_UNMET)
    # 実状態: v2 未達（4/103）＋ゲート全 NOT_RUN → experimental
    assert v2["release_eligible"] is False
    assert (
        release_decision(v2_release_eligible=False, gates=GATES, unmet=unmet)
        == "experimental"
    )
    # 反例: v2 が全条件 PASS でもゲート未承認なら experimental（live 側をクローズしない）
    assert (
        release_decision(v2_release_eligible=True, gates=GATES, unmet=[])
        == "experimental"
    )
    # 反例: ゲート全 PASS でも未達rowがあれば experimental
    all_pass = [{"id": g["id"], "status": "PASS"} for g in GATES]
    assert (
        release_decision(v2_release_eligible=True, gates=all_pass, unmet=[{"id": "x"}])
        == "experimental"
    )
    # 全必須条件 PASS＋ゲート全 PASS＋未達なしのときのみ operationally_verified（合成注入）
    assert (
        release_decision(v2_release_eligible=True, gates=all_pass, unmet=[])
        == "operationally_verified"
    )
    # skip≠PASS: 参照切れ5件で非継承の P01/P12/P13/P14/P15 は分子不入（v2 P 2/15）
    assert v2["p"]["passed"] == 2
    _record(
        "release_decision",
        {
            "decision": "experimental",
            "v2_release": {"passed": 4, "total": 103},
            "gates_not_run": [g["id"] for g in GATES],
        },
    )


# --------------------------------------------------------------------------
# 8. 実負荷（P12）は NOT_RUN 正直記録（模擬の代用を実負荷と報告しない）
# --------------------------------------------------------------------------


def test_real_load_is_recorded_not_run() -> None:
    plan = _plan()
    execution = _load_execution()
    assert "NOT_RUN" in plan.scope
    assert plan.load["backend"].startswith("fake")
    assert execution["real_tasks_completed"] == 0
    # fake 練習は完了した（負荷計画どおり）が、real load（24h/100実task 例）とは別記録
    assert execution["completed_fake_tasks"] == plan.load["task_count"]
    _record(
        "real_load",
        {
            "status": "NOT_RUN",
            "reason": "G1/G3/G6 未許可・実task/実モデル不使用。fake 境界の練習のみ実行（skip≠PASS）",
            "gates": ["G1", "G3", "G6"],
        },
    )
