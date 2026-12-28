"""F14 (Issue #28): Airbnb AHO fixed-benchmark head-to-head bridge contract tests.

Evidence categories are labeled per test (FOLLOWUP_TDD F14 counterexample
rule — offline and real-SDK evidence must stay separated):

- ``offline (fake)``: system python, an injected fake AHO client boundary and
  a synthetic fixed-benchmark runner/fixture.  No ``agent_harness_optimizer``
  SDK import or execution; no real benchmark data is used (synthetic only).
  The bridge pins the benchmark version and task identities by digest (F06
  duplicate-check convention), maps every candidate to the common task set,
  records the baseline head-to-head (quality delta + generation/evaluation/
  probe costs kept separate, F12 convention), re-evaluates under a fresh
  evaluation ID (A09, F02 convention) through the F06 GatePolicy/PairedEvaluator
  path (thresholds are NOT relaxed), and blocks adoption beyond the R04
  quality floor/tolerance.
- ``real-SDK``: NOT_RUN/BLOCKED.  The catalog (``oss_adapters.yaml``) records
  airbnb-aho at I1 FAKE_UPSTREAM_CONTRACT_IMPLEMENTED_OFFLINE (F17 stage
  promotion from I0; history retained in ``stage_history``): the install is
  a GitHub-source editable install (``uv pip install -e .``, not executed) and
  benchmark datasets, model credentials, and the fixed-version offline
  benchmark bridge remain unresolved.  The real CLI is not cloned or executed
  without controller approval.  skip != PASS; the real-SDK side of O04/C03
  stays honestly unmet.

Per-product C-condition mapping for the offline side lives in
var/runs/acceptance-followup-20261228/f14-report.md.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from optimizer_platform.contracts.candidate import (
    CandidateVersion,
    export_candidate_config,
    import_candidate_config,
)
from optimizer_platform.contracts.evaluation import (
    EvaluationEvidence,
    PairedTaskOutcome,
    TaskScore,
)
from optimizer_platform.contracts.execution import (
    NOT_APPLICABLE,
    CostBreakdown,
    ExecutionResult,
)
from optimizer_platform.integrations.optimizers.aho import (
    REAL_SDK_INSTALL_COMMAND,
    REAL_SDK_REASON,
    REAL_SDK_REVISION,
    REAL_SDK_STATUS,
    AHOBridgeError,
    adoption_decision,
    comparison_record,
    head_to_head_record,
    independent_evaluation,
    pin_benchmark_version,
    restore_candidate,
    run_candidate,
    run_fixed_benchmark,
)
from optimizer_platform.modules.evaluation.domain import (
    ComparisonPlan,
    GatePolicy,
    PairedEvaluator,
)

CATALOG_PATH = Path(__file__).resolve().parents[3] / "catalog" / "oss_adapters.yaml"

# Fixed-version pin recorded in catalog/oss_adapters.yaml (revision field).
PINNED_REVISION = "0d7652b42296c8df07532fa3787fc956250741e7"

# Synthetic fixed benchmark (no real benchmark data; F14 rule).
BENCHMARK_ID = "synthetic-aho-bridge"
BENCHMARK_REVISION = "bench-rev-1"
ENVIRONMENT_DIGEST = "env-synthetic-1"
VERIFIER_REVISION = "verifier-synthetic-1"
TASK_REVISION = "r1"
TASK_IDS = (
    "aho-bench-1",
    "aho-bench-2",
    "aho-bench-3",
    "aho-bench-4",
    "aho-bench-5",
)
TASK_SPLITS = ("train", "train", "validation", "validation", "test")

SYNTHETIC_BENCHMARK: dict[str, Any] = {
    "benchmark_id": BENCHMARK_ID,
    "revision": BENCHMARK_REVISION,
    "environment_digest": ENVIRONMENT_DIGEST,
    "verifier_revision": VERIFIER_REVISION,
    "tasks": [
        {"task_id": task_id, "revision": TASK_REVISION, "split": split}
        for task_id, split in zip(TASK_IDS, TASK_SPLITS)
    ],
}

PARENT_CONFIG: dict[str, Any] = {"model_ref": "base", "prompt_ref": "base"}
PROMPT_CHANGES: dict[str, Any] = {"prompt_ref": "aho-prompt-v1"}
MIDDLEWARE_CHANGES: dict[str, Any] = {"tool_policy": {"priority": ["tool_a", "tool_b"]}}

# Synthetic per-task quality tables (paired evidence; means drive the R04 gate).
BASELINE_SCORES = (1.0, 1.0, 1.0, 0.6, 0.6)  # mean 0.84
PROMPT_SCORES = (1.0, 1.0, 0.8, 0.6, 0.6)  # mean 0.80 == floor (boundary)
MIDDLEWARE_SCORES = (1.0, 0.95, 0.9, 0.65, 0.6)  # mean 0.82 (within tolerance)
BELOW_FLOOR_SCORES = (0.98, 0.98, 0.64, 0.6, 0.6)  # mean 0.76 < floor

SELECTION_RULE = "fixed_benchmark_head_to_head_v1"


# --------------------------------------------------------------------------
# evidence collection (F14_EVIDENCE_PATH; serial tests, atomic replace)
# --------------------------------------------------------------------------

_EVIDENCE_PATH = os.environ.get("F14_EVIDENCE_PATH")
_EVIDENCE: dict[str, Any] = {}


def _record(key: str, value: Any) -> None:
    """Merge one evidence entry into the run evidence file, atomically."""

    _EVIDENCE[key] = value
    if not _EVIDENCE_PATH:
        return
    path = Path(_EVIDENCE_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(_EVIDENCE, indent=2, ensure_ascii=False, sort_keys=True))
    os.replace(tmp, path)


def _load_evidence() -> dict[str, Any]:
    if _EVIDENCE_PATH and Path(_EVIDENCE_PATH).exists():
        return json.loads(Path(_EVIDENCE_PATH).read_text())
    return {}


# --------------------------------------------------------------------------
# injected fake boundaries (offline; no aho SDK, no real benchmark data)
# --------------------------------------------------------------------------


def _cost(**overrides: Any) -> CostBreakdown:
    base: dict[str, Any] = {
        "target_agent": NOT_APPLICABLE,
        "candidate_generation": NOT_APPLICABLE,
        "reflection": NOT_APPLICABLE,
        "judge": NOT_APPLICABLE,
        "retries": NOT_APPLICABLE,
        "local_compute": 0,
    }
    base.update(overrides)
    return CostBreakdown(**base)


def _policy() -> GatePolicy:
    # F06 defaults — thresholds are reused verbatim, never relaxed (R04).
    return GatePolicy(
        quality_floor=0.8,
        tolerance=0.2,
        min_samples=5,
        confidence_level=0.95,
        min_cost_reduction=0.1,
    )


class _FakeAhoClient:
    """Injected fake boundary for the AHO prompt/middleware candidate workflow.

    ``propose_candidate(parent, context, kind=..., benchmark=...)`` ->
    ``{"changes": {...}, "tasks": [...], "cost": CostBreakdown,
    "probe_cost": CostBreakdown | None, "benchmark": {...},
    "upstream_score": optional}``  (duck-typed; the real CLI is NOT_RUN).
    """

    revision = PINNED_REVISION

    def __init__(
        self,
        *,
        changes: dict[str, Any] | None = None,
        tasks: Any = "default",
        benchmark: dict[str, Any] | None = None,
        generation_cost: Any = "default",
        probe_cost: Any = "default",
        upstream_score: Any = None,
    ) -> None:
        self._changes = changes
        self._tasks = tasks
        self._benchmark = benchmark
        self._generation_cost = generation_cost
        self._probe_cost = probe_cost
        self._upstream_score = upstream_score
        self.calls: list[tuple[str, Any, Any]] = []

    def propose_candidate(
        self,
        parent: CandidateVersion,
        context: dict[str, Any],
        *,
        kind: str,
        benchmark: Any,
    ) -> dict[str, Any]:
        self.calls.append((kind, parent, context))
        default_changes = PROMPT_CHANGES if kind == "prompt" else MIDDLEWARE_CHANGES
        output: dict[str, Any] = {
            "changes": dict(
                self._changes if self._changes is not None else default_changes
            ),
            "tasks": (
                [
                    {"task_id": task_id, "revision": TASK_REVISION}
                    for task_id in TASK_IDS
                ]
                if self._tasks == "default"
                else self._tasks
            ),
            "cost": (
                _cost(candidate_generation=120)
                if self._generation_cost == "default"
                else self._generation_cost
            ),
            "probe_cost": (
                _cost(judge=80) if self._probe_cost == "default" else self._probe_cost
            ),
            "benchmark": self._benchmark
            or {"benchmark_id": BENCHMARK_ID, "revision": BENCHMARK_REVISION},
        }
        if self._upstream_score is not None:
            output["upstream_score"] = self._upstream_score
        return output


class _FakeBenchmarkRunner:
    """Injected fake fixed-benchmark runner producing paired evidence.

    Baseline side: strict per-task TaskScore list.  Candidate side:
    EvaluationEvidence envelope bound to the baseline/candidate identity
    (F06 trusted-evaluator convention).  Scores come from the synthetic
    tables only; no real benchmark data is read.
    """

    def __init__(
        self, candidate_scores: tuple[float, ...], candidate_cost: int
    ) -> None:
        self._candidate_scores = candidate_scores
        self._candidate_cost = candidate_cost
        self._baseline_hash: str | None = None
        self.calls: list[Any] = []

    def run(self, request: Any) -> ExecutionResult:
        self.calls.append(request)
        side = (
            "candidate"
            if request.idempotency_key.endswith("-candidate")
            else "baseline"
        )
        if side == "baseline":
            self._baseline_hash = request.config_hash
            output: Any = [
                TaskScore(
                    task_id=task_id,
                    score=score,
                    task_revision=request.task_revision,
                    success=score >= 0.5,
                )
                for task_id, score in zip(TASK_IDS, BASELINE_SCORES)
            ]
            cost = _cost(target_agent=1_000_000)
        else:
            pairs = tuple(
                PairedTaskOutcome(
                    task_id,
                    baseline,
                    candidate,
                    task_revision=request.task_revision,
                    baseline_verifier_success=baseline >= 0.5,
                    candidate_verifier_success=candidate >= 0.5,
                )
                for task_id, baseline, candidate in zip(
                    TASK_IDS, BASELINE_SCORES, self._candidate_scores
                )
            )
            output = EvaluationEvidence(
                pairs,
                task_revision=request.task_revision,
                environment_revision=request.environment_revision,
                baseline_hash=self._baseline_hash,
                candidate_hash=request.config_hash,
                evidence_id=request.idempotency_key,
            )
            cost = _cost(target_agent=self._candidate_cost)
        return ExecutionResult(
            config_hash=request.config_hash,
            task_revision=request.task_revision,
            environment_revision=request.environment_revision,
            terminal_status="SUCCEEDED",
            cost_breakdown=cost,
            output=output,
            idempotency_key=request.idempotency_key,
            verifier_revision=request.verifier_revision,
            config=request.config,
        )


def _parent() -> CandidateVersion:
    return CandidateVersion(config=dict(PARENT_CONFIG))


def _plan(parent: CandidateVersion) -> ComparisonPlan:
    return ComparisonPlan.from_experiment(
        baseline_hash=parent.hash,
        tasks=SYNTHETIC_BENCHMARK["tasks"],
        verifier_digest=VERIFIER_REVISION,
        policy=_policy(),
        selection_rule=SELECTION_RULE,
    )


def _run_one(
    *,
    kind: str,
    scores: tuple[float, ...],
    candidate_cost: int = 400_000,
    client: Any = None,
    evaluation: bool = True,
):
    """Generate → restore → run fixed benchmark → (optionally) evaluate."""

    parent = _parent()
    benchmark = pin_benchmark_version(SYNTHETIC_BENCHMARK)
    client = client if client is not None else _FakeAhoClient()
    run = run_candidate(client, parent, {}, kind=kind, benchmark=benchmark)
    version = restore_candidate(parent, run)
    runner = _FakeBenchmarkRunner(scores, candidate_cost)
    baseline, candidate_result = run_fixed_benchmark(
        runner=runner,
        parent=parent,
        candidate=version,
        benchmark=benchmark,
        idempotency_prefix=kind,
    )
    outcome = (
        independent_evaluation(
            PairedEvaluator(),
            baseline=baseline,
            candidate=candidate_result,
            policy=_policy(),
        )
        if evaluation
        else None
    )
    record = head_to_head_record(
        run=run,
        candidate_version=version,
        evaluation=outcome,
        candidate_result=candidate_result,
        plan_digest=_plan(parent).plan_digest(),
    )
    return parent, benchmark, run, version, baseline, candidate_result, outcome, record


# --------------------------------------------------------------------------
# main path: Given/When/Then (FOLLOWUP_TDD F14)
# --------------------------------------------------------------------------


def test_prompt_and_middleware_candidates_compare_on_fixed_benchmark() -> None:
    """offline (fake): prompt+middleware candidates, common-task mapping,
    baseline head-to-head record (quality delta + separated costs)."""

    parent = _parent()
    benchmark = pin_benchmark_version(SYNTHETIC_BENCHMARK)
    plan = _plan(parent)
    client = _FakeAhoClient()

    # Duplicate benchmark identities are refused by the F06 duplicate check.
    duplicated = dict(SYNTHETIC_BENCHMARK)
    duplicated["tasks"] = [
        *SYNTHETIC_BENCHMARK["tasks"],
        SYNTHETIC_BENCHMARK["tasks"][0],
    ]
    with pytest.raises(ValueError, match="duplicate task identities"):
        pin_benchmark_version(duplicated)

    records = []
    mappings = []
    for kind, scores, expected_delta in (
        ("prompt", PROMPT_SCORES, -0.04),
        ("middleware", MIDDLEWARE_SCORES, -0.02),
    ):
        run = run_candidate(client, parent, {}, kind=kind, benchmark=benchmark)
        assert run.benchmark.version_digest == benchmark.version_digest
        assert run.tasks.kind == kind
        assert tuple(run.tasks.identities) == tuple(
            sorted((task_id, TASK_REVISION) for task_id in TASK_IDS)
        )
        mappings.append(run.tasks)

        version = restore_candidate(parent, run)
        exported = export_candidate_config(version)
        reimported = import_candidate_config(exported, expected_hash=version.hash)
        assert reimported.hash == version.hash  # A04 lossless re-import

        runner = _FakeBenchmarkRunner(scores, 400_000)
        baseline, candidate_result = run_fixed_benchmark(
            runner=runner,
            parent=parent,
            candidate=version,
            benchmark=benchmark,
            idempotency_prefix=kind,
        )
        outcome = independent_evaluation(
            PairedEvaluator(),
            baseline=baseline,
            candidate=candidate_result,
            policy=_policy(),
        )
        # A09/F02: fresh independent evaluation ID, never a reused run ID.
        assert re.fullmatch(r"[0-9a-f]{32}", outcome.evaluation_id)
        assert outcome.evaluation_id not in {
            baseline.idempotency_key,
            candidate_result.idempotency_key,
        }
        assert outcome.gate_status == "PASS"
        assert outcome.quality_delta == pytest.approx(expected_delta)

        record = head_to_head_record(
            run=run,
            candidate_version=version,
            evaluation=outcome,
            candidate_result=candidate_result,
            plan_digest=plan.plan_digest(),
        )
        decision = adoption_decision(record)
        assert decision.adopted is True
        records.append((record, decision))

    comparison = comparison_record(
        benchmark=benchmark,
        plan_digest=plan.plan_digest(),
        records=[r for r, _ in records],
    )
    evidence = comparison.to_evidence()
    assert evidence["benchmark_version_digest"] == benchmark.version_digest
    assert evidence["plan_digest"] == plan.plan_digest()
    assert [item["kind"] for item in evidence["task_mappings"]] == [
        "prompt",
        "middleware",
    ]
    assert len(evidence["records"]) == 2

    _record(
        "benchmark",
        {
            "benchmark_id": BENCHMARK_ID,
            "revision": BENCHMARK_REVISION,
            "version_digest": benchmark.version_digest,
            "task_set_digest": benchmark.task_set_digest,
            "task_identities": [list(item) for item in benchmark.task_identities],
            "environment_digest": ENVIRONMENT_DIGEST,
            "synthetic": True,
        },
    )
    _record(
        "plan",
        {
            "plan_digest": plan.plan_digest(),
            "baseline_hash": parent.hash,
            "selection_rule": SELECTION_RULE,
            "sample_plan": [list(item) for item in plan.sample_plan],
        },
    )
    _record(
        "head_to_head",
        {
            **evidence,
            "adoptions": [
                {
                    "kind": record.kind,
                    "adopted": decision.adopted,
                    "reason": decision.reason,
                }
                for record, decision in records
            ],
        },
    )


# --------------------------------------------------------------------------
# cost separation (F12 convention; C05)
# --------------------------------------------------------------------------


def test_stage_costs_keep_generation_evaluation_probe_separate() -> None:
    """offline (fake): generation/evaluation/probe recorded separately."""

    _, _, run, version, _, candidate_result, outcome, record = _run_one(
        kind="prompt", scores=PROMPT_SCORES
    )
    assert outcome is not None
    assert record.stage_costs.stage_totals == {
        "generation": 120,
        "evaluation": 400_000,
        "probe": 80,
    }
    assert record.total_cost == 400_200
    assert record.cost_complete is True
    assert record.independent_evaluation is outcome
    assert version.hash == candidate_result.config_hash
    _record(
        "stage_costs",
        {
            "kind": run.kind,
            "stage_totals": record.stage_costs.stage_totals,
            "total_cost": record.total_cost,
            "cost_complete": record.cost_complete,
        },
    )


# --------------------------------------------------------------------------
# counterexample 1: missing task mapping is rejected
# --------------------------------------------------------------------------


def test_counterexample_missing_task_mapping_is_rejected() -> None:
    """offline (fake): absent/empty/unknown/partial task mapping refused;
    protected context refused before any client call; parent kept."""

    parent = _parent()
    benchmark = pin_benchmark_version(SYNTHETIC_BENCHMARK)
    parent_hash_before = parent.hash

    for tasks, match in (
        (None, "task mapping is missing"),
        ([], "task mapping is missing"),
        (
            [{"task_id": "not-in-benchmark", "revision": TASK_REVISION}],
            "unknown task identities",
        ),
        (
            [
                {"task_id": task_id, "revision": TASK_REVISION}
                for task_id in TASK_IDS[:-1]
            ],
            "does not cover the fixed benchmark task set",
        ),
    ):
        client = _FakeAhoClient(tasks=tasks)
        with pytest.raises(AHOBridgeError, match=match):
            run_candidate(client, parent, {}, kind="prompt", benchmark=benchmark)

    # Protected context is refused before the client is called at all.
    client = _FakeAhoClient()
    with pytest.raises(ValueError, match="protected"):
        run_candidate(
            client, parent, {"quality_floor": 0.5}, kind="prompt", benchmark=benchmark
        )
    assert client.calls == []

    assert parent.hash == parent_hash_before  # parent untouched
    _record(
        "counterexample_missing_tasks",
        {
            "rejected": 4,
            "protected_context_refused": True,
            "parent_hash": parent_hash_before,
        },
    )


# --------------------------------------------------------------------------
# counterexample 2: benchmark version mismatch (environment delta) refused
# --------------------------------------------------------------------------


def test_counterexample_benchmark_version_mismatch_is_rejected() -> None:
    """offline (fake): candidate generated on another benchmark version is
    refused by the bridge; the F06 evaluator layer holds on environment
    revision mismatch as well."""

    parent = _parent()
    benchmark = pin_benchmark_version(SYNTHETIC_BENCHMARK)
    client = _FakeAhoClient(
        benchmark={"benchmark_id": BENCHMARK_ID, "revision": "bench-rev-OTHER"}
    )
    with pytest.raises(AHOBridgeError, match="benchmark version mismatch"):
        run_candidate(client, parent, {}, kind="prompt", benchmark=benchmark)

    # Evaluator layer (F06 reuse): a different environment revision holds the
    # gate instead of silently comparing across environments.
    _, _, _run, _version, baseline, candidate_result, _, _ = _run_one(
        kind="prompt", scores=PROMPT_SCORES
    )
    drifted = dataclasses.replace(candidate_result, environment_revision="env-OTHER")
    report = PairedEvaluator().evaluate(baseline, drifted, _policy())
    assert report.gate_status == "INCONCLUSIVE"
    assert "environment_revision_mismatch" in report.reasons

    _record(
        "counterexample_environment_delta",
        {
            "bridge_rejected": True,
            "evaluator_gate": report.gate_status,
            "evaluator_reasons": list(report.reasons),
        },
    )


# --------------------------------------------------------------------------
# counterexample 3: upstream-score-only input cannot be adopted
# --------------------------------------------------------------------------


def test_counterexample_upstream_score_only_cannot_be_adopted() -> None:
    """offline (fake): an input carrying only the upstream score (no
    independent evaluation) is never adoptable; a high upstream score never
    leaks into the gate when an independent evaluation exists."""

    parent = _parent()
    benchmark = pin_benchmark_version(SYNTHETIC_BENCHMARK)
    client = _FakeAhoClient(upstream_score=0.99)
    run = run_candidate(client, parent, {}, kind="prompt", benchmark=benchmark)
    version = restore_candidate(parent, run)
    runner = _FakeBenchmarkRunner(PROMPT_SCORES, 400_000)
    _baseline, candidate_result = run_fixed_benchmark(
        runner=runner,
        parent=parent,
        candidate=version,
        benchmark=benchmark,
        idempotency_prefix="prompt",
    )

    # No independent evaluation: the upstream score alone cannot adopt.
    unevaluated = head_to_head_record(
        run=run,
        candidate_version=version,
        evaluation=None,
        candidate_result=candidate_result,
        plan_digest=_plan(parent).plan_digest(),
    )
    assert unevaluated.upstream_score == 0.99
    assert unevaluated.evaluation_id is None
    assert unevaluated.gate_status == "NOT_EVALUATED"
    decision = adoption_decision(unevaluated)
    assert decision.adopted is False
    assert decision.reason == "independent_evaluation_required"

    # With an independent evaluation the gate comes from paired evidence:
    # a below-floor candidate keeps its high upstream score out of the verdict.
    low_client = _FakeAhoClient(
        changes={"prompt_ref": "aho-prompt-low"}, upstream_score=0.99
    )
    low_run = run_candidate(low_client, parent, {}, kind="prompt", benchmark=benchmark)
    low_version = restore_candidate(parent, low_run)
    low_runner = _FakeBenchmarkRunner(BELOW_FLOOR_SCORES, 500_000)
    low_baseline, low_result = run_fixed_benchmark(
        runner=low_runner,
        parent=parent,
        candidate=low_version,
        benchmark=benchmark,
        idempotency_prefix="low",
    )
    outcome = independent_evaluation(
        PairedEvaluator(), baseline=low_baseline, candidate=low_result, policy=_policy()
    )
    assert outcome.quality_delta == pytest.approx(-0.08)  # paired evidence, not 0.99
    low_record = head_to_head_record(
        run=low_run,
        candidate_version=low_version,
        evaluation=outcome,
        candidate_result=low_result,
        plan_digest=_plan(parent).plan_digest(),
    )
    low_decision = adoption_decision(low_record)
    assert low_decision.adopted is False
    assert low_decision.reason.startswith("gate_not_pass")

    _record(
        "counterexample_upstream_score_only",
        {
            "unevaluated_adopted": decision.adopted,
            "unevaluated_reason": decision.reason,
            "upstream_score": 0.99,
            "evaluated_gate": outcome.gate_status,
            "evaluated_quality_delta": outcome.quality_delta,
            "evaluated_adopted": low_decision.adopted,
        },
    )


# --------------------------------------------------------------------------
# R04: quality floor + tolerance boundary (F06 GatePolicy; not relaxed)
# --------------------------------------------------------------------------


def test_r04_candidates_beyond_floor_and_tolerance_are_not_promoted() -> None:
    """offline (fake): a candidate at the floor (within tolerance) passes;
    one beyond the floor/tolerance is blocked from adoption."""

    policy = _policy()
    assert policy.quality_floor == 0.8  # F06 default reused verbatim
    assert policy.tolerance == 0.2

    _, _, _, _, _, _, at_floor, at_floor_record = _run_one(
        kind="prompt", scores=PROMPT_SCORES, candidate_cost=400_000
    )
    assert at_floor is not None
    assert at_floor.gate_status == "PASS"  # mean == floor, bound > -tolerance
    assert adoption_decision(at_floor_record).adopted is True

    _, _, _, _, _, _, below_floor, below_record = _run_one(
        kind="prompt", scores=BELOW_FLOOR_SCORES, candidate_cost=500_000
    )
    assert below_floor is not None
    assert below_floor.gate_status == "FAIL"
    assert "below_quality_floor" in below_floor.reasons
    assert "quality_regression" in below_floor.reasons  # bound beyond tolerance
    decision = adoption_decision(below_record)
    assert decision.adopted is False
    assert decision.reason.startswith("gate_not_pass")

    _record(
        "r04_boundary",
        {
            "policy": {
                "quality_floor": policy.quality_floor,
                "tolerance": policy.tolerance,
                "min_samples": policy.min_samples,
                "min_cost_reduction": policy.min_cost_reduction,
            },
            "at_floor": {
                "quality_delta": at_floor.quality_delta,
                "gate": at_floor.gate_status,
                "adopted": True,
            },
            "beyond_floor": {
                "quality_delta": below_floor.quality_delta,
                "gate": below_floor.gate_status,
                "reasons": list(below_floor.reasons),
                "adopted": decision.adopted,
            },
        },
    )


# --------------------------------------------------------------------------
# F12 convention: unaccounted stage cost holds adoption
# --------------------------------------------------------------------------


def test_unaccounted_probe_cost_blocks_adoption() -> None:
    """offline (fake): a missing probe cost keeps the total unknown; the
    candidate cannot be adopted on unmeasured spend (F12 hold convention)."""

    client = _FakeAhoClient(probe_cost=None)
    _, _, _, _, _, _, outcome, record = _run_one(
        kind="prompt", scores=PROMPT_SCORES, client=client
    )
    assert outcome is not None
    assert outcome.gate_status == "PASS"  # quality/cost gate itself passes
    assert record.cost_complete is False
    assert record.total_cost is None
    decision = adoption_decision(record)
    assert decision.adopted is False
    assert decision.reason == "cost_unaccounted"
    _record(
        "unaccounted_probe_cost",
        {
            "gate": outcome.gate_status,
            "cost_complete": record.cost_complete,
            "total_cost": record.total_cost,
            "adopted": decision.adopted,
            "reason": decision.reason,
        },
    )


# --------------------------------------------------------------------------
# real SDK: honest NOT_RUN record (skip != PASS)
# --------------------------------------------------------------------------


def test_real_sdk_workflow_is_recorded_not_run() -> None:
    assert REAL_SDK_STATUS == "NOT_RUN"
    assert REAL_SDK_REVISION == PINNED_REVISION
    assert "not executed" in REAL_SDK_INSTALL_COMMAND
    assert REAL_SDK_REASON  # non-empty justification

    catalog = yaml.safe_load(CATALOG_PATH.read_text())
    entry = next(a for a in catalog["candidates"] if a["id"] == "airbnb-aho")
    # F17 台帳決定（controller）: stage 昇格 I0→I1（fake-upstream 契約 bridge 実装）。
    # conscious pin update — drift 防止は維持し、履歴（stage_history）保持も主張する。
    assert entry["integration_stage"] == "I1"
    assert entry["status"] == "FAKE_UPSTREAM_CONTRACT_IMPLEMENTED_OFFLINE"
    assert entry["stage_history"][-1]["integration_stage"] == "I0"
    assert entry["revision"] == PINNED_REVISION
    assert "not executed" in entry["install_command"]
    assert entry["blocker"]
    # constants must not drift from the catalog record
    assert (
        entry["install_command"].split(" (")[0]
        == REAL_SDK_INSTALL_COMMAND.split(" (")[0]
    )
    assert sorted(entry["capabilities"]) == [
        "middleware_optimization",
        "prompt_optimization",
    ]

    # no aho SDK module was imported anywhere in this run
    assert not any(
        name == "agent_harness_optimizer" or name.startswith("agent_harness_optimizer.")
        for name in sys.modules
    )
    _record(
        "real_sdk",
        {
            "status": REAL_SDK_STATUS,
            "reason": REAL_SDK_REASON,
            "install_command": REAL_SDK_INSTALL_COMMAND,
            "revision": REAL_SDK_REVISION,
            "catalog_blocker": entry["blocker"],
        },
    )
