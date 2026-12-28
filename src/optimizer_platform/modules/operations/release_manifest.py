"""F17 (Issue #13/#31 series) — release aggregation at the Operations boundary.

DDD (FOLLOWUP_DDD.md): Operations owns 「証拠の解決と検証、障害対応、リリース集計」
(F03・07・17).  This module is pure stdlib: no SDK, no persistence.  The caller
injects every input —

- the pre-recorded load plan (``f17-load-plan.json``; criteria fixed BEFORE the
  run, soak_fake convention, never weakened afterwards),
- the v2 aggregation payload from F03 (``acceptance_status_v2``),
- catalog stage updates parsed from ``catalog/oss_adapters.yaml`` (history +
  evidence commit SHA + evidence file references; v1 history is never erased),
- approval-gate statuses (APPROVAL_GATES.md G1–G7),
- the dev_verify CI evidence JSON and the uv.lock digest,

and receives one machine-readable release manifest.  Per FINAL_ACCEPTANCE.md
「証拠とrelease判定」 the release decision stays ``experimental`` while any
required condition is unmet or any live gate is unapproved; only a full PASS of
every required condition with every gate approved yields ``operationally
verified``.  A fake rehearsal is never reported as real load; skips are never
counted as PASS.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

LOAD_PLAN_SCHEMA_VERSION = "f17-load-plan-v1"
MANIFEST_SCHEMA_VERSION = "f17-release-manifest-v1"
RUN_ID = "acceptance-followup-20261228"

_REQUIRED_PLAN_KEYS = (
    "schema_version",
    "recorded_at",
    "recorded_before_execution",
    "scope",
    "load",
    "quality_gate",
    "stop_criteria",
    "roles",
    "recovery",
    "acceptance",
)
_REQUIRED_ROLE_KEYS = ("operator", "implementer", "reviewer")
_REQUIRED_EXECUTION_KEYS = (
    "task_count",
    "completed_fake_tasks",
    "evaluation_pairs",
    "settled_total_micro_usd",
    "open_total_micro_usd",
    "non_terminal_trials",
    "recovery_seconds",
    "races_unresolved",
    "stop_criteria_violations",
)


class LoadPlanError(ValueError):
    """The pre-recorded load plan is missing a field or was changed after the fact."""


@dataclass(frozen=True)
class LoadPlan:
    """Pre-recorded load plan: load shape, stop criteria, roles, recovery target."""

    schema_version: str
    recorded_at: str
    recorded_before_execution: bool
    scope: str
    source_of_conventions: str
    load: Mapping[str, Any]
    quality_gate: Mapping[str, Any]
    stop_criteria: tuple[str, ...]
    roles: Mapping[str, str]
    recovery: Mapping[str, Any]
    acceptance: Mapping[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "recorded_at": self.recorded_at,
            "recorded_before_execution": self.recorded_before_execution,
            "scope": self.scope,
            "source_of_conventions": self.source_of_conventions,
            "load": dict(self.load),
            "quality_gate": dict(self.quality_gate),
            "stop_criteria": list(self.stop_criteria),
            "roles": dict(self.roles),
            "recovery": dict(self.recovery),
            "acceptance": dict(self.acceptance),
        }

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> LoadPlan:
        missing = [key for key in _REQUIRED_PLAN_KEYS if key not in raw]
        if missing:
            raise LoadPlanError(f"load plan missing key(s): {missing}")
        if raw["schema_version"] != LOAD_PLAN_SCHEMA_VERSION:
            raise LoadPlanError(
                f"schema_version {raw['schema_version']!r} != {LOAD_PLAN_SCHEMA_VERSION!r}"
            )
        # 実行後の勝手な変更を拒否: 計画は実行前に確定していなければならない。
        if raw["recorded_before_execution"] is not True:
            raise LoadPlanError(
                "recorded_before_execution must be true (plan fixed before the run)"
            )
        load = raw["load"]
        for key in ("task_count", "budget_limit_micro_usd"):
            value = load.get(key)
            if not isinstance(value, int) or value <= 0:
                raise LoadPlanError(f"load.{key} must be a positive int, got {value!r}")
        backend = load.get("backend")
        if not isinstance(backend, str) or not backend:
            raise LoadPlanError("load.backend must be a non-empty string")
        gate = raw["quality_gate"]
        for key in ("floor", "baseline_quality", "candidate_quality"):
            if not isinstance(gate.get(key), (int, float)):
                raise LoadPlanError(f"quality_gate.{key} must be numeric")
        if not isinstance(gate.get("min_samples"), int) or gate["min_samples"] <= 0:
            raise LoadPlanError("quality_gate.min_samples must be a positive int")
        criteria = raw["stop_criteria"]
        if (
            not isinstance(criteria, list)
            or not criteria
            or not all(isinstance(item, str) and item for item in criteria)
        ):
            raise LoadPlanError("stop_criteria must be a non-empty list of strings")
        roles = raw["roles"]
        if not isinstance(roles, Mapping) or any(
            key not in roles for key in _REQUIRED_ROLE_KEYS
        ):
            raise LoadPlanError(f"roles must define {_REQUIRED_ROLE_KEYS}")
        recovery = raw["recovery"]
        rto = recovery.get("target_rto_seconds")
        if not isinstance(rto, (int, float)) or rto <= 0:
            raise LoadPlanError("recovery.target_rto_seconds must be a positive number")
        if not isinstance(recovery.get("procedure"), str) or not recovery["procedure"]:
            raise LoadPlanError("recovery.procedure must be a non-empty string")
        if not isinstance(raw.get("acceptance"), Mapping) or not raw["acceptance"]:
            raise LoadPlanError("acceptance must be a non-empty mapping")
        return cls(
            schema_version=raw["schema_version"],
            recorded_at=str(raw["recorded_at"]),
            recorded_before_execution=True,
            scope=str(raw["scope"]),
            source_of_conventions=str(raw.get("source_of_conventions", "")),
            load=dict(load),
            quality_gate=dict(gate),
            stop_criteria=tuple(criteria),
            roles={key: str(roles[key]) for key in _REQUIRED_ROLE_KEYS},
            recovery=dict(recovery),
            acceptance=dict(raw["acceptance"]),
        )


def load_load_plan(path: Path) -> LoadPlan:
    """Read and schema-validate the pre-recorded load plan (never fabricated)."""

    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise LoadPlanError("load plan must be a JSON object")
    return LoadPlan.from_mapping(raw)


def plan_violations(plan: LoadPlan, execution: Mapping[str, Any]) -> list[str]:
    """Compare the executed run against the pre-recorded plan (stop criteria).

    Returns one violation string per broken stop criterion; an empty list means
    the execution matched the plan.  The completed task count and the evaluation
    pair count stay separate fields (F17 common ruling).
    """

    missing = [key for key in _REQUIRED_EXECUTION_KEYS if key not in execution]
    if missing:
        return [f"plan_mismatch: execution missing key(s): {missing}"]
    violations: list[str] = []
    task_count = plan.load["task_count"]
    if (
        execution["task_count"] != task_count
        or execution["completed_fake_tasks"] != task_count
    ):
        violations.append(
            f"plan_mismatch: completed {execution['completed_fake_tasks']}"
            f"/{execution['task_count']} != planned {task_count}"
        )
    if execution["evaluation_pairs"] < 1:
        violations.append("plan_mismatch: evaluation recorded zero pairs")
    limit = plan.load["budget_limit_micro_usd"]
    if execution["settled_total_micro_usd"] > limit:
        violations.append(
            f"budget_exceeded: settled {execution['settled_total_micro_usd']} > {limit}"
        )
    if execution["open_total_micro_usd"] > limit:
        violations.append(
            f"budget_exceeded: open {execution['open_total_micro_usd']} > {limit}"
        )
    if execution["non_terminal_trials"] != 0:
        violations.append(
            f"non_terminal_trials: {execution['non_terminal_trials']} trial(s) not terminal"
        )
    rto = plan.recovery["target_rto_seconds"]
    if execution["recovery_seconds"] > rto:
        violations.append(
            f"rto_missed: recovery {execution['recovery_seconds']}s > target {rto}s"
        )
    if execution["races_unresolved"] != 0:
        violations.append(
            f"generation_conflict_unresolved: {execution['races_unresolved']} race(s)"
        )
    if execution["stop_criteria_violations"]:
        violations.append(
            f"plan_mismatch: in-run violations {list(execution['stop_criteria_violations'])}"
        )
    return violations


def unmet_items(
    v2: Mapping[str, Any],
    gates: Sequence[Mapping[str, Any]],
    extra: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Enumerate every unmet required condition (gates, broken refs, non-inherited
    PASS, BLOCKED entries, plus caller-supplied real-SDK/live-side items).

    Each row carries an id, a kind, a reason and an evidence reference; nothing
    is dropped from the denominator (FINAL_ACCEPTANCE.md: skip ≠ PASS).
    """

    items: list[dict[str, Any]] = []
    for gate in gates:
        if gate.get("status") != "PASS":
            affects = ", ".join(gate.get("affects") or []) or "—"
            items.append(
                {
                    "id": f"gate-{gate['id']}",
                    "kind": "gate",
                    "status": gate.get("status", "NOT_RUN"),
                    "reason": f"{gate['id']} 未承認/NOT_RUN（対象: {affects}）",
                    "evidence": "docs/operations/APPROVAL_GATES.md",
                }
            )
    diagnostics = v2.get("diagnostics") or {}
    for item in diagnostics.get("missing_evidence") or []:
        items.append(
            {
                "id": f"broken-ref:{item['path']}",
                "kind": "broken_ref",
                "status": "NOT_RUN",
                "reason": f"v1 証拠参照切れ（F03 診断・非継承）: {item['path']}",
                "evidence": str(item.get("restoration", "")) or "参照切れ",
            }
        )
    for entry in v2.get("p", {}).get("entries") or []:
        if entry.get("v1_status") == "PASS" and not entry.get("inherited"):
            items.append(
                {
                    "id": entry["id"],
                    "kind": "not_inherited",
                    "status": entry.get("status", "NOT_RUN"),
                    "reason": f"v1 PASS を継承しない（証拠欠落）: {entry.get('reason', '')}",
                    "evidence": "catalog/acceptance_ledger.yaml",
                }
            )
    for entry in v2.get("o", {}).get("entries") or []:
        if entry.get("status") == "BLOCKED":
            items.append(
                {
                    "id": entry["id"],
                    "kind": "blocked",
                    "status": "BLOCKED",
                    "reason": f"{entry['id']} BLOCKED: {entry.get('reason', '')}",
                    "evidence": "catalog/acceptance_ledger.yaml",
                }
            )
    items.extend(dict(item) for item in extra)
    return items


def release_decision(
    *,
    v2_release_eligible: bool,
    gates: Sequence[Mapping[str, Any]],
    unmet: Sequence[Mapping[str, Any]],
) -> str:
    """FINAL_ACCEPTANCE.md「証拠とrelease判定」: experimental until everything passes.

    ``operationally verified`` only when every required condition passed (v2
    aggregation eligible), no unmet row remains and every approval gate is
    approved.  Any unapproved live gate, missing condition or unmet item keeps
    the release experimental — a fake rehearsal never closes the live side.
    """

    gates_ok = bool(gates) and all(gate.get("status") == "PASS" for gate in gates)
    if v2_release_eligible and gates_ok and not unmet:
        return "operationally_verified"
    return "experimental"


def build_release_manifest(
    *,
    repo_root: Path,
    head_commit: str,
    base_commit: str,
    sha_tracking: Sequence[Sequence[str]],
    v2: Mapping[str, Any],
    catalog_updates: Sequence[Mapping[str, Any]],
    gates: Sequence[Mapping[str, Any]],
    lock_digest: str,
    expected_lock_digest: str,
    load_plan: Mapping[str, Any],
    load_execution: Mapping[str, Any],
    monitoring: Mapping[str, Any],
    ci_evidence: Mapping[str, Any] | None,
    unmet: Sequence[Mapping[str, Any]],
    skip_breakdown: Mapping[str, int],
) -> dict[str, Any]:
    """Assemble the release manifest: CI + lock + v2 aggregation + catalog stage
    updates + load/recovery record + monitoring trials + unmet list + decision.

    All inputs are injected (pure function); the manifest is machine-readable and
    deterministic (no wall-clock timestamp — run-local artifacts live under
    ``var/runs/<run>/`` which is outside Git).
    """

    plan = LoadPlan.from_mapping(load_plan)
    violations = plan_violations(plan, load_execution)
    unmet_rows: list[dict[str, Any]] = [dict(item) for item in unmet]
    if ci_evidence is None:
        # CI 証拠が未生成なら未達として正直列挙（捏造しない・skip≠PASS）。
        unmet_rows.append(
            {
                "id": "ci-missing",
                "kind": "ci",
                "status": "NOT_RUN",
                "reason": "dev_verify 証拠未生成（捏造しない。生成後の再実行で反映）",
                "evidence": f"var/runs/{RUN_ID}/f17-dev-verify.json",
            }
        )
    decision = release_decision(
        v2_release_eligible=bool(v2["release_eligible"]), gates=gates, unmet=unmet_rows
    )

    o = v2["o"]
    c = v2["c"]
    p = v2["p"]
    release = v2["diagnostics"]["count_delta"]["v2_release"]
    c06_rows = [entry for entry in c["entries"] if entry["condition"] == "C06"]
    c06_passed_products = [
        entry["product"] for entry in c06_rows if entry["status"] == "PASS"
    ]
    c06_evidence = sorted(
        {
            path
            for entry in c06_rows
            if entry["status"] == "PASS"
            for path in entry.get("evidence") or []
        }
    )

    rationale: list[str] = []
    if not v2["release_eligible"]:
        rationale.append(
            f"v2 release {release['passed']}/{release['total']} — 全必須条件PASSではない"
        )
    for gate in gates:
        if gate.get("status") != "PASS":
            affects = ", ".join(gate.get("affects") or []) or "—"
            rationale.append(
                f"gate {gate['id']} {gate.get('status', 'NOT_RUN')}（対象: {affects}）"
            )
    if load_execution.get("real_tasks_completed") == 0:
        rationale.append(
            "実負荷（P12）NOT_RUN — fake 境界の練習のみ。模擬の代用を実負荷と報告しない"
        )
    telemetry = monitoring.get("telemetry") or {}
    if telemetry.get("real_contact") == "NOT_RUN":
        rationale.append("実連絡先・実サーバ NOT_RUN（P13 は offline 試行のみ）")
    if unmet_rows:
        rationale.append(f"未達項目 {len(unmet_rows)} 件（unmet に列挙・skip≠PASS）")

    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "run": RUN_ID,
        "repo_root": str(repo_root),
        "commits": {
            "head_commit_at_run": head_commit,
            "base_commit": base_commit,
            "f17_commit_note": (
                "F17 自身の commit SHA は plumbing コミット後に f17-report.md と "
                "f17-commit.txt へ記録（manifest は var/ 配・Git 管理外）。"
                "SHA 追跡表の commit が Git 管理アンカー。"
            ),
        },
        "sha_tracking": [
            {"issue": issue, "commit": commit, "verified_full_suite": suite}
            for issue, commit, suite in sha_tracking
        ],
        "ci": {
            "dev_verify_evidence": (ci_evidence or {}).get("path"),
            "verdicts": (ci_evidence or {}).get("verdicts"),
            "overall_exit": (ci_evidence or {}).get("overall_exit"),
            "full_suite_log": (
                f"var/runs/{RUN_ID}/f17-green-full-suite-system.log"
                "（変更後単一実行・終了コードは f17-report.md）"
            ),
            "missing_reason": None
            if ci_evidence
            else (
                "dev_verify 証拠ファイル未生成（未達として ci-missing を列挙・捏造しない）"
            ),
        },
        "lock": {
            "path": "uv.lock",
            "digest": lock_digest,
            "expected_digest": expected_lock_digest,
            "unchanged": lock_digest == expected_lock_digest,
        },
        "acceptance_v2": {
            "o": {"passed": o["passed"], "total": o["total"]},
            "c": {"passed": c["passed"], "total": c["total"]},
            "c06": {
                "passed": c["by_condition"]["C06"]["passed"],
                "total": c["by_condition"]["C06"]["total"],
                "products": c06_passed_products,
            },
            "p": {"passed": p["passed"], "total": p["total"]},
            "release": {"passed": release["passed"], "total": release["total"]},
            "v1_historical": v2["v1_historical"],
            "release_eligible": bool(v2["release_eligible"]),
        },
        "c06_reflection": {
            "v1_status": "PASS",
            "passed": c["by_condition"]["C06"]["passed"],
            "total": c["by_condition"]["C06"]["total"],
            "products": c06_passed_products,
            "evidence": c06_evidence,
            "note": (
                "C06 v1 PASS（optuna/opik の offline 契約）を反映。他製品は NOT_RUN のまま"
                "（8製品揃って初めて全体合格・分母から除かない・v1 履歴は消さない）。"
            ),
        },
        "catalog_stage_updates": [dict(item) for item in catalog_updates],
        "load": {
            "plan": plan.to_dict(),
            "execution": dict(load_execution),
            "violations": violations,
            "counts_recorded_separately": {
                "completed_fake_tasks": load_execution.get("completed_fake_tasks"),
                "evaluation_pairs": load_execution.get("evaluation_pairs"),
                "real_tasks_completed": load_execution.get("real_tasks_completed"),
            },
        },
        "monitoring": dict(monitoring),
        "gates": [dict(gate) for gate in gates],
        "unmet": unmet_rows,
        "skip_policy": {
            "skipped": sum(skip_breakdown.values()),
            "breakdown": dict(skip_breakdown),
            "counted_as_pass": False,
        },
        "release_decision": decision,
        "release_rationale": rationale,
    }
