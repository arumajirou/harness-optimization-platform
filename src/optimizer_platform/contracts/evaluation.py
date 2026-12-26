"""Evaluation DTOs: paired task evidence, costs, and gate reports."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from optimizer_platform.contracts.execution import CostBreakdown


@dataclass(frozen=True)
class TaskScore:
    """One task quality score and its independent verifier verdict."""

    task_id: str
    score: Any
    task_revision: str | None = None
    success: bool | None = None


@dataclass(frozen=True)
class PairedTaskOutcome:
    """Baseline and candidate outcomes for an explicit task identity/revision.

    Quality scores and binary verifier success are intentionally separate.  A
    continuous score must never be converted to success with a threshold.
    """

    task_id: str
    baseline: Any
    candidate: Any
    task_revision: str | None = None
    baseline_verifier_success: bool | None = None
    candidate_verifier_success: bool | None = None

    @property
    def baseline_score(self) -> Any:
        return self.baseline

    @property
    def candidate_score(self) -> Any:
        return self.candidate


@dataclass(frozen=True)
class EvaluationEvidence:
    """A complete paired evidence set attached to an execution result.

    Identity fields are optional at the DTO layer for legacy callers, but the
    trusted evaluator requires them when complete pairs are supplied.  This
    prevents an output payload from silently becoming an identified evidence
    envelope.
    """

    pairs: tuple[PairedTaskOutcome, ...]
    task_revision: str | None = None
    environment_revision: str | None = None
    baseline_hash: str | None = None
    candidate_hash: str | None = None
    evidence_id: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "pairs", tuple(self.pairs))


@dataclass(frozen=True)
class EvaluationReport:
    quality: float | None = None
    cost: CostBreakdown | None = None
    uncertainty: float | None = None
    gate_status: str = "INCONCLUSIVE"  # PASS | FAIL | INCONCLUSIVE
    reasons: tuple[str, ...] = ()
    baseline_quality: float | None = None
    candidate_quality: float | None = None
    confidence_bound: float | None = None
    baseline_cost: CostBreakdown | None = None
    candidate_cost: CostBreakdown | None = None
    cost_metric: str | None = None
    baseline_cost_per_success: float | None = None
    candidate_cost_per_success: float | None = None
    experiment_id: str | None = None
    baseline_hash: str | None = None
    candidate_hash: str | None = None
    task_revision: str | None = None
    environment_revision: str | None = None
    evidence_id: str | None = None
    evaluation_split: str | None = None
    final_holdout_confirmed: bool | None = None
