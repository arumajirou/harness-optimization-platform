"""Evaluation context: validated paired non-inferiority and cost gates.

The default confidence method is a one-sided Student-t bound for the mean of
paired task-score differences.  It uses task-level pairs, never just aggregate
scores.  Binary task outcomes (0/1) are supported; the method and its limits are
documented in docs/architecture/INTEGRATED_PLATFORM.md and README.md.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import Enum
from typing import Any

from optimizer_platform.contracts.evaluation import (
    EvaluationEvidence,
    EvaluationReport,
    PairedTaskOutcome,
    TaskScore,
)
from optimizer_platform.contracts.execution import CostBreakdown, ExecutionResult


class GateStatus(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    INCONCLUSIVE = "INCONCLUSIVE"


@dataclass(frozen=True)
class GatePolicy:
    quality_floor: float
    tolerance: float = 0.0
    min_samples: int = 2
    confidence_level: float = 0.95
    min_cost_reduction: float = 0.0
    cost_metric: str = "total_usd_per_successful_task"

    def __post_init__(self) -> None:
        for name in ("quality_floor", "tolerance", "confidence_level", "min_cost_reduction"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"{name} must be a finite number")
        if not 0.0 <= self.quality_floor <= 1.0:
            raise ValueError("quality_floor must be between 0 and 1")
        if not 0.0 <= self.tolerance <= 1.0:
            raise ValueError("tolerance must be between 0 and 1")
        if isinstance(self.min_samples, bool) or not isinstance(self.min_samples, int) or self.min_samples < 1:
            raise ValueError("min_samples must be a positive integer")
        if not 0.0 < self.confidence_level < 1.0:
            raise ValueError("confidence_level must be strictly between 0 and 1")
        if not 0.0 <= self.min_cost_reduction <= 1.0:
            raise ValueError("min_cost_reduction must be between 0 and 1")
        if self.cost_metric != "total_usd_per_successful_task":
            raise ValueError(f"unsupported cost metric {self.cost_metric!r}")


@dataclass(frozen=True)
class GateResult:
    status: GateStatus
    reasons: tuple[str, ...] = ()
    confidence_bound: float | None = None
    baseline_quality: float | None = None
    candidate_quality: float | None = None
    baseline_cost: CostBreakdown | None = None
    candidate_cost: CostBreakdown | None = None
    cost_metric: str | None = None
    baseline_cost_per_success: float | None = None
    candidate_cost_per_success: float | None = None
    uncertainty: float | None = None

    def to_report(self) -> EvaluationReport:
        return EvaluationReport(
            quality=self.candidate_quality,
            cost=self.candidate_cost,
            uncertainty=self.uncertainty,
            gate_status=self.status.value,
            reasons=self.reasons,
            baseline_quality=self.baseline_quality,
            candidate_quality=self.candidate_quality,
            confidence_bound=self.confidence_bound,
            baseline_cost=self.baseline_cost,
            candidate_cost=self.candidate_cost,
            cost_metric=self.cost_metric,
            baseline_cost_per_success=self.baseline_cost_per_success,
            candidate_cost_per_success=self.candidate_cost_per_success,
        )


def _canonical_digest(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _task_identity(task: Mapping[str, Any]) -> tuple[str, str]:
    task_id = task.get("task_id")
    revision = task.get("revision", task.get("task_revision"))
    if not task_id or not revision:
        raise ValueError("every plan task requires task_id and revision")
    return str(task_id), str(revision)


def split_task_digest(tasks: Sequence[Mapping[str, Any]], split: str) -> str:
    """Digest of the sorted task identities belonging to one split."""

    identities = sorted(
        _task_identity(task) for task in tasks if task.get("split") == split
    )
    return _canonical_digest(identities)


def task_identity_duplicates(tasks: Sequence[Mapping[str, Any]]) -> list[tuple[str, str]]:
    """Identities used more than once (MDD ComparisonPlan duplicate check)."""

    seen: dict[tuple[str, str], int] = {}
    for task in tasks:
        key = _task_identity(task)
        seen[key] = seen.get(key, 0) + 1
    return [key for key, count in seen.items() if count > 1]


@dataclass(frozen=True)
class ComparisonPlan:
    """Pre-fixed comparison plan (FOLLOWUP_MDD), fixed before the first proposal.

    The plan is a pure digest record: it is derived from the experiment's
    baseline identity, split-composed task identities, verifier, gate policy
    and selection rule, and it is immutable.  Any later change of the
    underlying data surfaces as a digest mismatch at the confirmation
    boundary instead of silently redefining the comparison.
    """

    baseline_hash: str
    task_set_digest: str
    train_digest: str
    validation_digest: str
    holdout_digest: str
    verifier_digest: str
    policy_digest: str
    selection_rule: str
    sample_plan: tuple[tuple[str, int], ...]

    @classmethod
    def from_experiment(
        cls,
        *,
        baseline_hash: str,
        tasks: Sequence[Mapping[str, Any]],
        verifier_digest: str,
        policy: GatePolicy,
        selection_rule: str,
    ) -> ComparisonPlan:
        duplicates = task_identity_duplicates(tasks)
        if duplicates:
            raise ValueError(
                f"duplicate task identities in comparison plan: {sorted(duplicates)}"
            )
        splits: dict[str, int] = {}
        for task in tasks:
            split = task.get("split")
            if split not in {"train", "validation", "test"}:
                raise ValueError(f"unknown split {split!r} in comparison plan")
            splits[split] = splits.get(split, 0) + 1
        policy_digest = _canonical_digest(
            [
                policy.quality_floor,
                policy.tolerance,
                policy.min_samples,
                policy.confidence_level,
                policy.min_cost_reduction,
                policy.cost_metric,
            ]
        )
        return cls(
            baseline_hash=str(baseline_hash),
            task_set_digest=_canonical_digest(
                sorted(_task_identity(task) for task in tasks)
            ),
            train_digest=split_task_digest(tasks, "train"),
            validation_digest=split_task_digest(tasks, "validation"),
            holdout_digest=split_task_digest(tasks, "test"),
            verifier_digest=str(verifier_digest),
            policy_digest=policy_digest,
            selection_rule=str(selection_rule),
            sample_plan=tuple(sorted(splits.items())),
        )

    def plan_digest(self) -> str:
        return _canonical_digest(
            [
                self.baseline_hash,
                self.task_set_digest,
                self.train_digest,
                self.validation_digest,
                self.holdout_digest,
                self.verifier_digest,
                self.policy_digest,
                self.selection_rule,
                [list(item) for item in self.sample_plan],
            ]
        )

    def matches(self, other: ComparisonPlan) -> bool:
        return isinstance(other, ComparisonPlan) and (
            self.plan_digest() == other.plan_digest()
        )


def _score(value: Any) -> float:
    if isinstance(value, bool):
        return float(value)
    if not isinstance(value, (int, float)):
        raise ValueError("score must be numeric")  # noqa: TRY004
    result = float(value)
    if not math.isfinite(result) or not 0.0 <= result <= 1.0:
        raise ValueError("score must be finite and between 0 and 1")
    return result


def _pair_from_mapping(item: Mapping[str, Any], index: int) -> PairedTaskOutcome:
    raw_task_id = item.get("task_id")
    task_id = str(raw_task_id) if raw_task_id is not None else f"task-{index}"
    baseline = item.get("baseline", item.get("baseline_score", item.get("baseline_success")))
    candidate = item.get("candidate", item.get("candidate_score", item.get("candidate_success")))
    if baseline is None or candidate is None:
        raise ValueError("paired outcome is missing a score")
    return PairedTaskOutcome(
        task_id=task_id,
        baseline=baseline,
        candidate=candidate,
        task_revision=item.get("task_revision"),
        baseline_verifier_success=item.get(
            "baseline_verifier_success", item.get("baseline_task_success")
        ),
        candidate_verifier_success=item.get(
            "candidate_verifier_success", item.get("candidate_task_success")
        ),
    )


def _normalise_paired_outcomes(value: Any) -> list[PairedTaskOutcome]:
    if isinstance(value, EvaluationEvidence):
        return list(value.pairs)
    if isinstance(value, Mapping):
        value = value.get("pairs", value.get("paired_outcomes"))
        if value is None:
            raise ValueError("evaluation mapping does not contain pairs")
    if isinstance(value, (str, bytes)) or not isinstance(value, Iterable):
        raise ValueError("paired outcomes must be a sequence")  # noqa: TRY004
    pairs: list[PairedTaskOutcome] = []
    for index, item in enumerate(value):
        if isinstance(item, PairedTaskOutcome):
            pairs.append(item)
        elif isinstance(item, Mapping):
            pairs.append(_pair_from_mapping(item, index))
        elif isinstance(item, (tuple, list)) and len(item) == 2:
            pairs.append(PairedTaskOutcome(f"task-{index}", item[0], item[1]))
        else:
            raise ValueError("invalid paired outcome")
    return pairs


def _normalise_side(value: Any, *, strict: bool = False) -> list[TaskScore]:
    if isinstance(value, EvaluationEvidence):
        return [
            TaskScore(
                task_id=pair.task_id,
                score=pair.baseline,
                task_revision=pair.task_revision,
                success=pair.baseline_verifier_success,
            )
            for pair in value.pairs
        ]
    if isinstance(value, Mapping) and "baseline" in value:
        value = value["baseline"]
    if isinstance(value, (str, bytes)) or not isinstance(value, Iterable):
        raise ValueError("task outcomes must be a sequence")  # noqa: TRY004
    result: list[TaskScore] = []
    for index, item in enumerate(value):
        if isinstance(item, TaskScore):
            score = item
        elif isinstance(item, Mapping):
            raw_task_id = item.get("task_id")
            task_id = str(raw_task_id) if raw_task_id is not None else (None if strict else f"task-{index}")
            quality = item.get("score", item.get("quality"))
            if quality is None:
                # ``success`` was accepted as a legacy binary quality score;
                # it is not used as a substitute for the separate verdict.
                quality = item.get("success")
            if quality is None:
                raise ValueError("task outcome is missing a score")
            # debt3 allowlist: strict mode deliberately passes a missing
            # task_id through as None (TaskScore does not validate; downstream
            # treats task_id as an opaque key).  Runtime behavior unchanged.
            score = TaskScore(
                task_id=task_id,  # type: ignore[arg-type]
                score=quality,
                task_revision=item.get("task_revision"),
                success=item.get("success", item.get("verifier_success")),
            )
        else:
            if strict:
                raise ValueError("task outcomes require explicit identity and revision")
            score = TaskScore(task_id=f"task-{index}", score=item)
        if strict and (not score.task_id or not score.task_revision):
            raise ValueError("task outcomes require explicit identity and revision")
        result.append(score)
    return result


def _pair_sides(baseline: Any, candidate: Any, *, strict: bool = False) -> list[PairedTaskOutcome]:
    left = _normalise_side(baseline, strict=strict)
    right = _normalise_side(candidate, strict=strict)
    left_by_id: dict[tuple[str, str | None], TaskScore] = {}
    right_by_id: dict[tuple[str, str | None], TaskScore] = {}
    for score in left:
        key = (score.task_id, score.task_revision)
        if key in left_by_id:
            raise ValueError("duplicate baseline task identity")
        left_by_id[key] = score
    for score in right:
        key = (score.task_id, score.task_revision)
        if key in right_by_id:
            raise ValueError("duplicate candidate task identity")
        right_by_id[key] = score
    if set(left_by_id) != set(right_by_id):
        raise ValueError("baseline and candidate task identities differ")
    return [
        PairedTaskOutcome(
            task_id=key[0],
            baseline=left_by_id[key].score,
            candidate=right_by_id[key].score,
            task_revision=key[1],
            baseline_verifier_success=left_by_id[key].success,
            candidate_verifier_success=right_by_id[key].success,
        )
        for key in left_by_id
    ]


def _validated_pairs(
    paired_outcomes: Any,
    baseline_outcomes: Any,
    candidate_outcomes: Any,
    *,
    strict: bool = False,
) -> tuple[list[PairedTaskOutcome], str | None]:
    try:
        if paired_outcomes is not None:
            pairs = _normalise_paired_outcomes(paired_outcomes)
        elif baseline_outcomes is not None or candidate_outcomes is not None:
            if baseline_outcomes is None or candidate_outcomes is None:
                return [], "paired_evidence_required"
            pairs = _pair_sides(baseline_outcomes, candidate_outcomes, strict=strict)
        else:
            return [], "paired_evidence_required"
        # Validate every value before doing any aggregate calculation.
        for pair in pairs:
            _score(pair.baseline)
            _score(pair.candidate)
            if not pair.task_id:
                raise ValueError("task_id is required")
            if strict and not pair.task_revision:
                raise ValueError("task_revision is required")
            for verdict in (
                pair.baseline_verifier_success,
                pair.candidate_verifier_success,
            ):
                if verdict is not None and type(verdict) is not bool:
                    raise ValueError("verifier success must be boolean or unknown")
        identities = [
            (pair.task_id, pair.task_revision) if strict else pair.task_id
            for pair in pairs
        ]
        if len(set(identities)) != len(identities):
            raise ValueError("duplicate paired task identity")
        return pairs, None
    except (TypeError, ValueError, AttributeError):
        return [], "invalid_quality_evidence"


def _cost_per_success(cost: CostBreakdown | None, pairs: Sequence[PairedTaskOutcome], side: str) -> float | None:
    if cost is None or cost.has_unknown():
        return None
    total = cost.total()
    if total is None:
        return None
    verdicts = [getattr(pair, f"{side}_verifier_success") for pair in pairs]
    if any(verdict is None for verdict in verdicts):
        return None
    if any(type(verdict) is not bool for verdict in verdicts):
        raise ValueError("verifier success must be boolean or unknown")
    successes = sum(verdicts)
    if successes == 0:
        return None
    return (total / 1_000_000) / successes


def _beta_continued_fraction(a: float, b: float, x: float) -> float:
    """Evaluate the continued fraction used by the regularized beta function."""

    max_iterations = 200
    epsilon = 3.0e-14
    tiny = 1.0e-300
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < tiny:
        d = tiny
    d = 1.0 / d
    h = d
    for m in range(1, max_iterations + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < tiny:
            d = tiny
        c = 1.0 + aa / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < tiny:
            d = tiny
        c = 1.0 + aa / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < epsilon:
            return h
    raise ArithmeticError("Student-t beta continued fraction did not converge")


def _regularized_beta(x: float, a: float, b: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    front = math.exp(
        math.lgamma(a + b)
        - math.lgamma(a)
        - math.lgamma(b)
        + a * math.log(x)
        + b * math.log1p(-x)
    )
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _beta_continued_fraction(a, b, x) / a
    return 1.0 - front * _beta_continued_fraction(b, a, 1.0 - x) / b


def _student_t_cdf(value: float, degrees_freedom: int) -> float:
    x = degrees_freedom / (degrees_freedom + value * value)
    tail = 0.5 * _regularized_beta(x, degrees_freedom / 2.0, 0.5)
    return tail if value < 0.0 else 1.0 - tail


def _student_t_ppf(probability: float, degrees_freedom: int) -> float:
    """Inverse Student-t CDF using only the Python standard library."""

    if not 0.0 < probability < 1.0 or degrees_freedom < 1:
        raise ValueError("invalid Student-t probability or degrees of freedom")
    low, high = -1.0, 1.0
    for _ in range(200):
        if _student_t_cdf(low, degrees_freedom) <= probability:
            break
        low *= 2.0
    else:
        raise ArithmeticError("could not bracket Student-t quantile")
    for _ in range(200):
        if _student_t_cdf(high, degrees_freedom) >= probability:
            break
        high *= 2.0
    else:
        raise ArithmeticError("could not bracket Student-t quantile")
    for _ in range(100):
        midpoint = (low + high) / 2.0
        if _student_t_cdf(midpoint, degrees_freedom) < probability:
            low = midpoint
        else:
            high = midpoint
    return (low + high) / 2.0


def evaluate_gate(
    policy: GatePolicy,
    baseline_quality: float | None = None,
    candidate_quality: float | None = None,
    sample_count: int | None = None,
    cost_known: bool = True,
    *,
    paired_outcomes: Any = None,
    baseline_outcomes: Any = None,
    candidate_outcomes: Any = None,
    baseline_cost: CostBreakdown | None = None,
    candidate_cost: CostBreakdown | None = None,
    strict_evidence: bool = False,
) -> GateResult:
    """Evaluate quality and cost without promoting on incomplete evidence.

    ``baseline_quality``/``candidate_quality`` are retained only as legacy
    inputs.  They deliberately cannot produce PASS without paired outcomes.
    """

    if not isinstance(policy, GatePolicy):
        raise TypeError("policy must be a GatePolicy")
    pairs, evidence_error = _validated_pairs(
        paired_outcomes, baseline_outcomes, candidate_outcomes, strict=strict_evidence
    )
    reasons: list[str] = []
    if evidence_error:
        reasons.append(evidence_error)
    if sample_count is not None:
        if isinstance(sample_count, bool) or not isinstance(sample_count, int) or sample_count < 0:
            reasons.append("invalid_sample_count")
        elif pairs and sample_count != len(pairs):
            reasons.append("sample_count_mismatch")
    if len(pairs) < policy.min_samples or (pairs and len(pairs) < 2):
        reasons.append("insufficient_samples")
    if not cost_known:
        reasons.append("unknown_cost")
    if pairs and evidence_error is None and any(
        getattr(pair, f"{side}_verifier_success") is None
        for pair in pairs
        for side in ("baseline", "candidate")
    ):
        reasons.append("verifier_success_required")

    baseline_mean: float | None = None
    candidate_mean: float | None = None
    lower_bound: float | None = None
    standard_error: float | None = None
    if pairs and evidence_error is None and len(pairs) >= 2:
        baseline_values = [_score(pair.baseline) for pair in pairs]
        candidate_values = [_score(pair.candidate) for pair in pairs]
        baseline_mean = sum(baseline_values) / len(pairs)
        candidate_mean = sum(candidate_values) / len(pairs)
        differences = [c - b for b, c in zip(baseline_values, candidate_values)]
        mean_difference = sum(differences) / len(differences)
        variance = sum((value - mean_difference) ** 2 for value in differences) / (len(differences) - 1)
        standard_error = math.sqrt(variance / len(differences))
        if len(differences) >= policy.min_samples:
            if variance == 0.0:
                # Repeated observations do not prove population certainty.  Keep
                # the observed mean available, but do not manufacture a t bound.
                reasons.append("zero_variance")
            else:
                t_critical = _student_t_ppf(policy.confidence_level, len(differences) - 1)
                lower_bound = mean_difference - t_critical * standard_error
                if lower_bound < -policy.tolerance:
                    reasons.append("quality_regression")
            if candidate_mean < policy.quality_floor:
                reasons.append("below_quality_floor")
    elif pairs and evidence_error is None and len(pairs) == 1:
        reasons.append("confidence_bound_unavailable")

    baseline_metric: float | None = None
    candidate_metric: float | None = None
    if baseline_cost is None or candidate_cost is None or not cost_known:
        if "unknown_cost" not in reasons:
            reasons.append("unknown_cost")
    else:
        baseline_metric = _cost_per_success(baseline_cost, pairs, "baseline")
        candidate_metric = _cost_per_success(candidate_cost, pairs, "candidate")
        if baseline_metric is None or candidate_metric is None:
            if baseline_cost.has_unknown() or candidate_cost.has_unknown():
                reasons.append("unknown_cost")
            elif "verifier_success_required" not in reasons:
                reasons.append("no_successful_tasks")
        elif not pairs or evidence_error is not None or len(pairs) < 2:
            # Cost is not enough to turn incomplete quality evidence into a FAIL.
            pass
        else:
            required_max = baseline_metric * (1.0 - policy.min_cost_reduction)
            if candidate_metric >= baseline_metric or candidate_metric > required_max:
                reasons.append("cost_improvement_required")

    # Preserve order while removing duplicate reasons.
    reasons = list(dict.fromkeys(reasons))
    quality_hold = {
        "paired_evidence_required",
        "invalid_quality_evidence",
        "invalid_sample_count",
        "sample_count_mismatch",
        "insufficient_samples",
        "confidence_bound_unavailable",
        "zero_variance",
        "verifier_success_required",
    }
    quality_fail = {"below_quality_floor", "quality_regression"}
    cost_fail = {"cost_improvement_required"}
    if any(reason in quality_fail for reason in reasons) and not any(reason in quality_hold for reason in reasons) or any(reason in cost_fail for reason in reasons) and not any(
        reason in quality_hold | {"unknown_cost", "no_successful_tasks"} for reason in reasons
    ):
        status = GateStatus.FAIL
    elif reasons:
        status = GateStatus.INCONCLUSIVE
    else:
        status = GateStatus.PASS
    return GateResult(
        status=status,
        reasons=tuple(reasons),
        confidence_bound=lower_bound,
        baseline_quality=baseline_mean,
        candidate_quality=candidate_mean,
        baseline_cost=baseline_cost,
        candidate_cost=candidate_cost,
        cost_metric=policy.cost_metric if baseline_metric is not None and candidate_metric is not None else None,
        baseline_cost_per_success=baseline_metric,
        candidate_cost_per_success=candidate_metric,
        uncertainty=standard_error,
    )


def _policy_from(value: Any) -> GatePolicy:
    if isinstance(value, GatePolicy):
        return value
    if isinstance(value, Mapping):
        return GatePolicy(**dict(value))
    raise TypeError("policy must be GatePolicy or a mapping")


def _output_evidence(output: Any) -> EvaluationEvidence | None:
    if isinstance(output, EvaluationEvidence):
        return output
    if isinstance(output, Mapping) and ("pairs" in output or "paired_outcomes" in output):
        return EvaluationEvidence(
            pairs=tuple(_normalise_paired_outcomes(output)),
            task_revision=output.get("task_revision"),
            environment_revision=output.get("environment_revision"),
            baseline_hash=output.get("baseline_hash"),
            candidate_hash=output.get("candidate_hash"),
            evidence_id=output.get("evidence_id"),
        )
    return None


def _unique_reasons(reasons: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(reasons))


def _hold_report(
    reasons: Iterable[str], baseline: ExecutionResult, candidate: ExecutionResult
) -> EvaluationReport:
    return EvaluationReport(
        gate_status="INCONCLUSIVE",
        reasons=_unique_reasons(reasons),
        baseline_cost=baseline.cost_breakdown,
        candidate_cost=candidate.cost_breakdown,
        baseline_hash=baseline.config_hash or None,
        candidate_hash=candidate.config_hash or None,
        task_revision=candidate.task_revision or None,
        environment_revision=candidate.environment_revision or None,
        evidence_id=candidate.idempotency_key or None,
    )


def _validate_evidence_envelope(
    evidence: EvaluationEvidence, baseline: ExecutionResult, candidate: ExecutionResult
) -> tuple[str, ...]:
    reasons: list[str] = []
    expected = {
        "task_revision": candidate.task_revision,
        "environment_revision": candidate.environment_revision,
        "baseline_hash": baseline.config_hash,
        "candidate_hash": candidate.config_hash,
        "evidence_id": candidate.idempotency_key,
    }
    for field, expected_value in expected.items():
        if not expected_value or getattr(evidence, field) != expected_value:
            reasons.append("evidence_identity_mismatch")
    for pair in evidence.pairs:
        if pair.task_revision != candidate.task_revision:
            reasons.append("evidence_identity_mismatch")
    return _unique_reasons(reasons)


def _baseline_side(output: Any) -> list[TaskScore]:
    if output is None:
        raise ValueError("baseline evidence is required")
    return _normalise_side(output, strict=True)


def _trusted_pairs(baseline: ExecutionResult, candidate: ExecutionResult) -> tuple[list[PairedTaskOutcome], tuple[str, ...]]:
    """Build pairs without allowing candidate output to supply baseline truth."""

    try:
        candidate_evidence = _output_evidence(candidate.output)
        baseline_evidence = _output_evidence(baseline.output)
        if baseline_evidence is not None:
            baseline_identity_reasons = _validate_evidence_envelope(
                baseline_evidence, baseline, baseline
            )
            if baseline_identity_reasons:
                return [], baseline_identity_reasons
        if candidate_evidence is not None:
            identity_reasons = _validate_evidence_envelope(
                candidate_evidence, baseline, candidate
            )
            # Validate the candidate pairs before comparing task sets so a
            # malformed/forged pair has a precise, hold-only reason.
            pairs, evidence_error = _validated_pairs(
                candidate_evidence, None, None, strict=True
            )
            if evidence_error is not None:
                return [], (evidence_error,)
            if identity_reasons:
                return [], identity_reasons
            baseline_side = _baseline_side(baseline.output)
            baseline_by_id = {
                (score.task_id, score.task_revision): score for score in baseline_side
            }
            candidate_by_id = {
                (pair.task_id, pair.task_revision): pair for pair in pairs
            }
            if len(baseline_by_id) != len(baseline_side) or set(baseline_by_id) != set(candidate_by_id):
                return [], ("paired_evidence_mismatch",)
            for key, pair in candidate_by_id.items():
                trusted = baseline_by_id[key]
                if (
                    _score(pair.baseline) != _score(trusted.score)
                    or pair.baseline_verifier_success != trusted.success
                ):
                    return [], ("baseline_evidence_mismatch",)
            return pairs, ()

        if candidate.output is None or baseline.output is None:
            return [], ("paired_evidence_required",)
        candidate_output = candidate.output
        # A candidate may provide only its own side.  If it also provides a
        # baseline side, that side is checked against the trusted baseline and
        # can never replace it.
        if isinstance(candidate_output, Mapping) and "candidate" in candidate_output:
            if "baseline" in candidate_output:
                supplied_baseline = _normalise_side(candidate_output["baseline"], strict=True)
                trusted_baseline = _baseline_side(baseline.output)
                if _pair_sides(trusted_baseline, supplied_baseline, strict=True) != _pair_sides(
                    trusted_baseline, trusted_baseline, strict=True
                ):
                    return [], ("baseline_evidence_mismatch",)
            candidate_output = candidate_output["candidate"]
        pairs = _pair_sides(
            _baseline_side(baseline.output),
            _normalise_side(candidate_output, strict=True),
            strict=True,
        )
        pairs, evidence_error = _validated_pairs(pairs, None, None, strict=True)
        if evidence_error is not None:
            return [], (evidence_error,)
        return pairs, ()
    except (TypeError, ValueError, AttributeError):
        return [], ("invalid_quality_evidence",)


class PairedEvaluator:
    """Evaluator port implementation using trusted paired execution evidence."""

    def evaluate(self, baseline: ExecutionResult, candidate: ExecutionResult, policy: Any) -> EvaluationReport:
        gate_policy = _policy_from(policy)
        reasons: list[str] = []
        if (
            not baseline.is_terminal()
            or baseline.terminal_status != "SUCCEEDED"
            or baseline.execution_state != "COMPLETED"
        ):
            reasons.append("baseline_execution_not_successful")
        if (
            not candidate.is_terminal()
            or candidate.terminal_status != "SUCCEEDED"
            or candidate.execution_state != "COMPLETED"
        ):
            reasons.append("execution_not_successful")
        if baseline.billing_state in {"UNKNOWN", "UNCERTAIN"} or candidate.billing_state in {
            "UNKNOWN",
            "UNCERTAIN",
        }:
            reasons.append("billing_reconciliation_required")
        if (
            not baseline.task_revision
            or not candidate.task_revision
            or baseline.task_revision != candidate.task_revision
        ):
            reasons.append("task_revision_mismatch")
        if (
            not baseline.environment_revision
            or not candidate.environment_revision
            or baseline.environment_revision != candidate.environment_revision
        ):
            reasons.append("environment_revision_mismatch")
        if not baseline.config_hash or not candidate.config_hash:
            reasons.append("evidence_identity_mismatch")
        if reasons:
            return _hold_report(reasons, baseline, candidate)

        pairs, evidence_reasons = _trusted_pairs(baseline, candidate)
        if evidence_reasons:
            return _hold_report(evidence_reasons, baseline, candidate)
        result = evaluate_gate(
            gate_policy,
            paired_outcomes=pairs,
            baseline_cost=baseline.cost_breakdown,
            candidate_cost=candidate.cost_breakdown,
            strict_evidence=True,
        )
        return replace(
            result.to_report(),
            baseline_hash=baseline.config_hash,
            candidate_hash=candidate.config_hash,
            task_revision=candidate.task_revision,
            environment_revision=candidate.environment_revision,
            evidence_id=candidate.idempotency_key,
        )


# A descriptive alias for callers that prefer an explicit function name.
evaluate_paired_gate = evaluate_gate
