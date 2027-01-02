"""Airbnb Agent Harness Optimizer contract adapter (real CLI NOT_RUN).

F14 (Issue #28): head-to-head candidate comparison on a fixed benchmark.
Real SDK/CLI execution is NOT_RUN/BLOCKED — the catalog
(``catalog/oss_adapters.yaml``) records airbnb-aho at I0
(OFFICIAL_CONTRACT_REVIEWED_NOT_IMPLEMENTED): the install is a GitHub-source
editable install (``uv pip install -e .``, not executed; not PyPI) and the
benchmark datasets, model credentials, and fixed-version offline benchmark
bridge remain unresolved.  The real CLI is not cloned or executed without
controller approval; real benchmark data is never used by this bridge.

The bridge below is SDK-, DB- and integration-independent: the candidate
client, fixed-benchmark runner and evaluator are injected and only platform
contracts plus the F06 evaluation domain are used.  It pins the benchmark
version and task identities by digest (F06 duplicate-check convention),
maps prompt/middleware candidates to the common task set, restores each
candidate to an immutable full config (A04 export/re-import identical hash),
records the baseline head-to-head (quality delta; generation/evaluation/probe
costs kept separate, F12 convention), re-evaluates under a fresh independent
evaluation ID (A09, F02 convention) through the F06 GatePolicy/PairedEvaluator
path (thresholds are reused verbatim, never relaxed), and blocks adoption of
candidates beyond the R04 quality floor/tolerance, of unaccounted stage cost
(F12 hold convention), and of upstream-score-only input (no independent
evaluation ⇒ never adoptable).
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from optimizer_platform.contracts.candidate import (
    PROTECTED_FIELDS,
    CandidateProposal,
    CandidateVersion,
    canonical_hash,
    export_candidate_config,
    import_candidate_config,
)
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.execution import (
    CostBreakdown,
    ExecutionRequest,
    ExecutionResult,
)
from optimizer_platform.integrations.optimizers.client import ClientOptimizer
from optimizer_platform.modules.evaluation.domain import task_identity_duplicates
from optimizer_platform.modules.optimization.domain import compose_candidate


class AHOOptimizer(ClientOptimizer):
    source = "airbnb_aho"


# --------------------------------------------------------------------------
# real SDK status (honest record; skip != PASS)
# --------------------------------------------------------------------------

REAL_SDK_STATUS = "NOT_RUN"
REAL_SDK_REVISION = "0d7652b42296c8df07532fa3787fc956250741e7"
REAL_SDK_INSTALL_COMMAND = "uv pip install -e . (not executed)"
REAL_SDK_REASON = (
    "airbnb-aho install is a GitHub-source editable install (not executed; "
    "not PyPI) and the benchmark datasets, model credentials, and "
    "fixed-version offline benchmark bridge are unresolved "
    "(catalog/oss_adapters.yaml I0 blocker); real CLI execution requires "
    "controller approval"
)

# Catalog capabilities: prompt_optimization, middleware_optimization.
CANDIDATE_KINDS: tuple[str, ...] = ("prompt", "middleware")


class AHOBridgeError(ValueError):
    """An AHO candidate cannot be mapped into the fixed-benchmark comparison."""


# --------------------------------------------------------------------------
# bridge value objects
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class BenchmarkVersion:
    """A fixed benchmark pinned by digest (version + task identities)."""

    benchmark_id: str
    revision: str
    version_digest: str
    task_set_digest: str
    task_identities: tuple[tuple[str, str], ...]
    task_revision: str
    environment_digest: str
    verifier_revision: str | None


@dataclass(frozen=True)
class TaskMapping:
    """One candidate's coverage of the common benchmark task set."""

    kind: str
    identities: tuple[tuple[str, str], ...]
    digest: str


@dataclass(frozen=True)
class CandidateRun:
    """One prompt/middleware candidate generation through the client."""

    kind: str
    revision: str | None
    benchmark: BenchmarkVersion
    parent: CandidateVersion
    changes: Mapping[str, Any]
    tasks: TaskMapping
    generation_cost: CostBreakdown | None
    probe_cost: CostBreakdown | None
    upstream_score: Any = None


@dataclass(frozen=True)
class IndependentEvaluation:
    """Independent re-evaluation under a fresh evaluation ID (A09)."""

    evaluation_id: str
    gate_status: str
    reasons: tuple[str, ...] = ()
    quality_delta: float | None = None
    report: EvaluationReport | None = None


@dataclass(frozen=True)
class StageCosts:
    """Generation/evaluation/probe costs kept separate (F12 convention)."""

    generation: CostBreakdown | None
    evaluation: CostBreakdown | None
    probe: CostBreakdown | None

    @staticmethod
    def _stage_total(cost: CostBreakdown | None) -> int | None:
        if cost is None or cost.has_unknown():
            return None
        return cost.total()

    @property
    def stage_totals(self) -> dict[str, int | None]:
        return {
            "generation": self._stage_total(self.generation),
            "evaluation": self._stage_total(self.evaluation),
            "probe": self._stage_total(self.probe),
        }

    @property
    def total(self) -> int | None:
        """Sum of the accounted stages; None while any stage is unaccounted."""

        totals = self.stage_totals.values()
        if any(value is None for value in totals):
            return None
        return sum(int(value) for value in totals if value is not None)

    @property
    def complete(self) -> bool:
        return self.total is not None


@dataclass(frozen=True)
class HeadToHeadRecord:
    """One candidate's baseline head-to-head record (machine-readable)."""

    kind: str
    candidate_hash: str
    benchmark_version_digest: str
    task_mapping: TaskMapping
    plan_digest: str
    quality_delta: float | None
    gate_status: str
    evaluation_id: str | None
    stage_costs: StageCosts
    total_cost: int | None
    cost_complete: bool
    upstream_score: Any
    independent_evaluation: IndependentEvaluation | None


@dataclass(frozen=True)
class ComparisonRecord:
    """Homogeneous head-to-head comparison of one fixed benchmark."""

    benchmark_version_digest: str
    task_set_digest: str
    plan_digest: str
    task_mappings: tuple[TaskMapping, ...]
    records: tuple[HeadToHeadRecord, ...]

    def to_evidence(self) -> dict[str, Any]:
        return {
            "benchmark_version_digest": self.benchmark_version_digest,
            "task_set_digest": self.task_set_digest,
            "plan_digest": self.plan_digest,
            "task_mappings": [
                {
                    "kind": mapping.kind,
                    "task_identities": [list(item) for item in mapping.identities],
                    "digest": mapping.digest,
                }
                for mapping in self.task_mappings
            ],
            "records": [
                {
                    "kind": record.kind,
                    "candidate_hash": record.candidate_hash,
                    "quality_delta": record.quality_delta,
                    "gate_status": record.gate_status,
                    "evaluation_id": record.evaluation_id,
                    "stage_costs": record.stage_costs.stage_totals,
                    "total_cost": record.total_cost,
                    "cost_complete": record.cost_complete,
                    "upstream_score": record.upstream_score,
                }
                for record in self.records
            ],
        }


@dataclass(frozen=True)
class AdoptionDecision:
    adopted: bool
    reason: str


# --------------------------------------------------------------------------
# bridge functions (pure; client/runner/evaluator are injected)
# --------------------------------------------------------------------------


def pin_benchmark_version(benchmark: Mapping[str, Any]) -> BenchmarkVersion:
    """Pin a fixed benchmark by digest: version + task identities.

    Task identities follow the F06 convention (task_id + revision, duplicate
    identities refused); the paired-evaluation path requires a single task
    revision across the benchmark.  No real benchmark data is read here.
    """

    if not isinstance(benchmark, Mapping):
        raise AHOBridgeError("benchmark must be a mapping")
    benchmark_id = benchmark.get("benchmark_id")
    revision = benchmark.get("revision")
    environment_digest = benchmark.get("environment_digest")
    if not isinstance(benchmark_id, str) or not benchmark_id:
        raise AHOBridgeError("benchmark requires a non-empty benchmark_id")
    if not isinstance(revision, str) or not revision:
        raise AHOBridgeError("benchmark requires a non-empty revision")
    if not isinstance(environment_digest, str) or not environment_digest:
        raise AHOBridgeError("benchmark requires a non-empty environment_digest")
    verifier_revision = benchmark.get("verifier_revision")
    if verifier_revision is not None and not isinstance(verifier_revision, str):
        raise AHOBridgeError("benchmark verifier_revision must be a string or None")
    tasks = benchmark.get("tasks")
    if not isinstance(tasks, (list, tuple)) or not tasks:
        raise AHOBridgeError("benchmark requires a non-empty task list")
    identities: list[tuple[str, str]] = []
    for task in tasks:
        if not isinstance(task, Mapping):
            raise AHOBridgeError("benchmark tasks must be mappings")
        task_id = task.get("task_id")
        task_revision = task.get("revision")
        split = task.get("split")
        if not isinstance(task_id, str) or not task_id:
            raise AHOBridgeError("benchmark tasks require a task_id")
        if not isinstance(task_revision, str) or not task_revision:
            raise AHOBridgeError("benchmark tasks require a revision")
        if split not in {"train", "validation", "test"}:
            raise AHOBridgeError(f"unknown split {split!r} in benchmark")
        identities.append((task_id, task_revision))
    duplicates = task_identity_duplicates(
        [
            {"task_id": task_id, "revision": task_revision}
            for task_id, task_revision in identities
        ]
    )
    if duplicates:
        raise AHOBridgeError(
            f"duplicate task identities in benchmark: {sorted(duplicates)}"
        )
    task_revisions = {task_revision for _, task_revision in identities}
    if len(task_revisions) != 1:
        raise AHOBridgeError(
            "fixed benchmark requires a single task revision for paired evaluation"
        )
    ordered = tuple(sorted(identities))
    return BenchmarkVersion(
        benchmark_id=benchmark_id,
        revision=revision,
        version_digest=canonical_hash(
            {"benchmark_id": benchmark_id, "revision": revision}
        ),
        task_set_digest=canonical_hash({"tasks": [list(item) for item in ordered]}),
        task_identities=ordered,
        task_revision=next(iter(task_revisions)),
        environment_digest=environment_digest,
        verifier_revision=verifier_revision,
    )


def _optional_cost(value: Any, label: str) -> CostBreakdown | None:
    if value is None:
        return None
    if not isinstance(value, CostBreakdown):
        raise AHOBridgeError(f"{label} cost must be a CostBreakdown or None")
    return value


def _map_common_tasks(
    kind: str, tasks_out: Any, benchmark: BenchmarkVersion
) -> TaskMapping:
    """Map a candidate onto the common task set (missing ⇒ refused).

    A candidate must cover exactly the fixed benchmark task set: partial
    coverage cannot be paired against the baseline (F06 paired-evidence
    convention), and unknown identities never enter the comparison.
    """

    if not isinstance(tasks_out, (list, tuple)) or not tasks_out:
        raise AHOBridgeError("candidate task mapping is missing")
    identities: list[tuple[str, str]] = []
    for item in tasks_out:
        if not isinstance(item, Mapping):
            raise AHOBridgeError("candidate tasks must be mappings")
        task_id = item.get("task_id")
        task_revision = item.get("revision")
        if not isinstance(task_id, str) or not task_id:
            raise AHOBridgeError("candidate tasks require a task_id")
        if not isinstance(task_revision, str) or not task_revision:
            raise AHOBridgeError("candidate tasks require a revision")
        identities.append((task_id, task_revision))
    known = set(benchmark.task_identities)
    unknown = sorted(key for key in identities if key not in known)
    if unknown:
        raise AHOBridgeError(
            f"candidate mapping has unknown task identities: {unknown}"
        )
    if len(set(identities)) != len(identities):
        raise AHOBridgeError("duplicate task identity in candidate mapping")
    if set(identities) != known:
        raise AHOBridgeError(
            "candidate mapping does not cover the fixed benchmark task set"
        )
    ordered = tuple(sorted(identities))
    return TaskMapping(
        kind=kind,
        identities=ordered,
        digest=canonical_hash(
            {"kind": kind, "identities": [list(item) for item in ordered]}
        ),
    )


def run_candidate(
    client: Any,
    parent: CandidateVersion,
    context: dict[str, Any],
    *,
    kind: str,
    benchmark: BenchmarkVersion,
) -> CandidateRun:
    """Generate one prompt/middleware candidate through the injected client.

    Refuses protected context before any client call; validates the output
    shape (changes mapping, common-task mapping, benchmark declaration,
    stage costs).  A candidate declared on another benchmark version is
    refused (environment delta), never silently re-pinned.  The upstream
    score is recorded for audit only; it never participates in adoption.
    """

    if not isinstance(context, dict):
        raise TypeError("context must be a dict")
    protected = PROTECTED_FIELDS & set(context)
    if protected:
        raise ValueError(
            f"optimizer context contains protected fields: {sorted(protected)}"
        )
    if kind not in CANDIDATE_KINDS:
        raise AHOBridgeError(f"unknown candidate kind {kind!r}")
    if not isinstance(benchmark, BenchmarkVersion):
        raise TypeError("benchmark must be a pinned BenchmarkVersion")
    if not callable(getattr(client, "propose_candidate", None)):
        raise AHOBridgeError(
            "aho client must provide a callable propose_candidate method"
        )
    output = client.propose_candidate(
        parent, dict(context), kind=kind, benchmark=benchmark
    )
    if not isinstance(output, Mapping):
        raise AHOBridgeError("propose_candidate output must be a mapping")
    changes = output.get("changes")
    if not isinstance(changes, Mapping):
        raise AHOBridgeError("candidate output must contain a changes mapping")
    tasks = _map_common_tasks(kind, output.get("tasks"), benchmark)
    declared = output.get("benchmark")
    if not isinstance(declared, Mapping):
        raise AHOBridgeError("candidate output must declare its benchmark version")
    declared_id = declared.get("benchmark_id")
    declared_revision = declared.get("revision")
    if not isinstance(declared_id, str) or not isinstance(declared_revision, str):
        raise AHOBridgeError(
            "candidate benchmark declaration requires benchmark_id and revision"
        )
    if (
        canonical_hash({"benchmark_id": declared_id, "revision": declared_revision})
        != benchmark.version_digest
    ):
        raise AHOBridgeError(
            f"benchmark version mismatch: candidate {declared_id}@{declared_revision} "
            f"!= pinned {benchmark.benchmark_id}@{benchmark.revision}"
        )
    return CandidateRun(
        kind=kind,
        revision=getattr(client, "revision", None),
        benchmark=benchmark,
        parent=parent,
        changes=dict(changes),
        tasks=tasks,
        generation_cost=_optional_cost(output.get("cost"), "generation"),
        probe_cost=_optional_cost(output.get("probe_cost"), "probe"),
        upstream_score=output.get("upstream_score"),
    )


def restore_candidate(parent: CandidateVersion, run: CandidateRun) -> CandidateVersion:
    """Restore the candidate diff to the full config and prove lossless re-import.

    A04: export → re-import keeps the identical complete-config hash.  The
    diff is validated by the candidate contract, so protected/non-searchable
    fields raise ``ProposalRejected`` (never silently repaired).
    """

    if not isinstance(run, CandidateRun):
        raise TypeError("run must be a CandidateRun")
    proposal = CandidateProposal(
        optimizer_source="airbnb_aho",
        parent_hash=parent.hash,
        changed_fields=tuple(run.changes),
        config_diff=dict(run.changes),
    )
    version = compose_candidate(parent, proposal)
    exported = export_candidate_config(version)
    reimported = import_candidate_config(exported, expected_hash=version.hash)
    if reimported.hash != version.hash:  # defensive; import_candidate_config checks
        raise AHOBridgeError("aho full config re-import mismatch")
    return version


def run_fixed_benchmark(
    *,
    runner: Any,
    parent: CandidateVersion,
    candidate: CandidateVersion,
    benchmark: BenchmarkVersion,
    idempotency_prefix: str,
) -> tuple[ExecutionResult, ExecutionResult]:
    """Run baseline and candidate on the pinned fixed benchmark.

    The injected runner owns benchmark execution (synthetic fixture offline;
    the real AHO benchmark is NOT_RUN); each side gets its own idempotency
    key.  Returns ``(baseline_result, candidate_result)``.
    """

    if not callable(getattr(runner, "run", None)):
        raise AHOBridgeError("benchmark runner must provide a callable run method")
    if not isinstance(idempotency_prefix, str) or not idempotency_prefix:
        raise ValueError("idempotency_prefix must be a non-empty string")
    task_payload: dict[str, Any] = {
        "benchmark_id": benchmark.benchmark_id,
        "revision": benchmark.revision,
        "tasks": [list(item) for item in benchmark.task_identities],
    }
    results: list[ExecutionResult] = []
    for side, version in (("baseline", parent), ("candidate", candidate)):
        config = version.to_payload()
        request = ExecutionRequest(
            config_hash=canonical_hash(config),
            task_revision=benchmark.task_revision,
            environment_revision=benchmark.environment_digest,
            idempotency_key=f"{idempotency_prefix}-{side}",
            config=config,
            task=task_payload,
            verifier_revision=benchmark.verifier_revision,
        )
        result = runner.run(request)
        if not isinstance(result, ExecutionResult):
            raise AHOBridgeError("benchmark runner must return an ExecutionResult")
        results.append(result)
    return results[0], results[1]


def independent_evaluation(
    evaluator: Any,
    *,
    baseline: ExecutionResult,
    candidate: ExecutionResult,
    policy: Any,
) -> IndependentEvaluation:
    """Re-evaluate the candidate under a fresh evaluation ID (A09, F02).

    The quality delta is the paired-evidence means difference; an upstream
    score is never substituted.  An unevaluated candidate stays unadoptable
    (see :func:`adoption_decision`).
    """

    if not isinstance(baseline, ExecutionResult) or not isinstance(
        candidate, ExecutionResult
    ):
        raise TypeError("baseline and candidate must be ExecutionResult")
    if not callable(getattr(evaluator, "evaluate", None)):
        raise AHOBridgeError("evaluator must provide a callable evaluate method")
    evaluation_id = uuid.uuid4().hex
    report = evaluator.evaluate(baseline, candidate, policy)
    quality_delta: float | None = None
    if report.candidate_quality is not None and report.baseline_quality is not None:
        quality_delta = report.candidate_quality - report.baseline_quality
    return IndependentEvaluation(
        evaluation_id=evaluation_id,
        gate_status=report.gate_status,
        reasons=tuple(report.reasons),
        quality_delta=quality_delta,
        report=report,
    )


def head_to_head_record(
    *,
    run: CandidateRun,
    candidate_version: CandidateVersion,
    evaluation: IndependentEvaluation | None,
    candidate_result: ExecutionResult,
    plan_digest: str,
) -> HeadToHeadRecord:
    """Assemble one candidate's head-to-head record for machine-readable evidence.

    Generation/probe costs come from the candidate run, the evaluation cost
    from the benchmark result (F12 separation); an unaccounted stage keeps
    the total unknown.  Without an independent evaluation the record stays
    ``NOT_EVALUATED`` and unadoptable.
    """

    if not isinstance(run, CandidateRun):
        raise TypeError("run must be a CandidateRun")
    if not isinstance(candidate_result, ExecutionResult):
        raise TypeError("candidate_result must be an ExecutionResult")
    stage_costs = StageCosts(
        generation=run.generation_cost,
        evaluation=candidate_result.cost_breakdown,
        probe=run.probe_cost,
    )
    return HeadToHeadRecord(
        kind=run.kind,
        candidate_hash=candidate_version.hash,
        benchmark_version_digest=run.benchmark.version_digest,
        task_mapping=run.tasks,
        plan_digest=str(plan_digest),
        quality_delta=evaluation.quality_delta if evaluation is not None else None,
        gate_status=evaluation.gate_status
        if evaluation is not None
        else "NOT_EVALUATED",
        evaluation_id=evaluation.evaluation_id if evaluation is not None else None,
        stage_costs=stage_costs,
        total_cost=stage_costs.total,
        cost_complete=stage_costs.complete,
        upstream_score=run.upstream_score,
        independent_evaluation=evaluation,
    )


def comparison_record(
    *,
    benchmark: BenchmarkVersion,
    plan_digest: str,
    records: list[HeadToHeadRecord] | tuple[HeadToHeadRecord, ...],
) -> ComparisonRecord:
    """Bundle head-to-head records into one homogeneous comparison.

    Records from another benchmark version or plan are refused: the fixed
    comparison (benchmark digest + F06 ComparisonPlan digest) is immutable
    for the whole head-to-head.
    """

    if not records:
        raise AHOBridgeError("comparison requires at least one head-to-head record")
    expected_benchmark = benchmark.version_digest
    expected_plan = str(plan_digest)
    for record in records:
        if (
            record.benchmark_version_digest != expected_benchmark
            or record.plan_digest != expected_plan
        ):
            raise AHOBridgeError(
                "heterogeneous comparison records: benchmark version or plan mismatch"
            )
    return ComparisonRecord(
        benchmark_version_digest=expected_benchmark,
        task_set_digest=benchmark.task_set_digest,
        plan_digest=expected_plan,
        task_mappings=tuple(record.task_mapping for record in records),
        records=tuple(records),
    )


def adoption_decision(record: HeadToHeadRecord) -> AdoptionDecision:
    """R04 adoption gate: independent evaluation + accounted cost + PASS.

    Upstream-score-only input (no independent evaluation) is never
    adoptable; an unaccounted stage cost holds adoption (F12 convention);
    the gate itself is the F06 result — quality floor and tolerance are
    enforced there verbatim, never relaxed here.
    """

    if record.independent_evaluation is None:
        return AdoptionDecision(adopted=False, reason="independent_evaluation_required")
    if not record.cost_complete:
        return AdoptionDecision(adopted=False, reason="cost_unaccounted")
    if record.gate_status != "PASS":
        reasons = ",".join(record.independent_evaluation.reasons) or "gate_not_pass"
        return AdoptionDecision(adopted=False, reason=f"gate_not_pass:{reasons}")
    return AdoptionDecision(adopted=True, reason="adopted")
