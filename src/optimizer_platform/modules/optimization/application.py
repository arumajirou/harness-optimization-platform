"""Composition of optimizer adapters without direct deployment writes."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from optimizer_platform.contracts.candidate import CandidateProposal, CandidateVersion
from optimizer_platform.contracts.capabilities import AdapterCapabilities
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.execution import (
    COST_CATEGORIES,
    NOT_APPLICABLE,
    CostBreakdown,
)
from optimizer_platform.contracts.ports import Optimizer
from optimizer_platform.modules.optimization.domain import compose_candidate


def _merge_cost_coverage(proposals: Sequence[CandidateProposal]) -> CostBreakdown:
    """Combine disjoint category coverage without turning unknown into zero."""

    if any(proposal.cost_breakdown is None for proposal in proposals):
        return CostBreakdown()
    merged: dict[str, int | None | str] = {}
    for category in COST_CATEGORIES:
        values = [getattr(proposal.cost_breakdown, category) for proposal in proposals]
        if any(value is None for value in values):
            merged[category] = None
        elif all(value == NOT_APPLICABLE for value in values):
            merged[category] = NOT_APPLICABLE
        else:
            merged[category] = sum(
                0 if value == NOT_APPLICABLE else value for value in values
            )
    return CostBreakdown(**merged)


class ComposedOptimizer:
    """Run optimizers in order and return one proposal for the final config."""

    def __init__(
        self,
        optimizers: Sequence[Optimizer],
        *,
        budget_allocations: Mapping[str, int] | None = None,
        require_disjoint_fields: bool = False,
    ) -> None:
        if not optimizers:
            raise ValueError("at least one optimizer is required")
        self._optimizers = list(optimizers)
        names = [optimizer.name() for optimizer in self._optimizers]
        if budget_allocations is not None:
            if len(set(names)) != len(names) or set(budget_allocations) != set(names):
                raise ValueError(
                    "budget allocation must name each optimizer exactly once"
                )
            for amount in budget_allocations.values():
                if (
                    isinstance(amount, bool)
                    or not isinstance(amount, int)
                    or amount <= 0
                ):
                    raise ValueError("budget allocation must be a positive integer")
        self._budget_allocations = dict(budget_allocations or {})
        self._require_disjoint_fields = require_disjoint_fields
        if require_disjoint_fields:
            seen: set[str] = set()
            for optimizer in self._optimizers:
                declare = getattr(optimizer, "editable_fields", None)
                fields = set(declare()) if callable(declare) else set()
                overlap = seen & fields
                if overlap:
                    raise ValueError(f"optimizer field overlap: {sorted(overlap)}")
                seen.update(fields)
        self._last_proposals: list[CandidateProposal] = []

    @property
    def budget_allocations(self) -> dict[str, int]:
        return dict(self._budget_allocations)

    @property
    def editable_fields(self) -> tuple[str, ...]:
        fields: list[str] = []
        for optimizer in self._optimizers:
            declare = getattr(optimizer, "editable_fields", None)
            if callable(declare):
                fields.extend(declare())
        return tuple(dict.fromkeys(fields))

    def name(self) -> str:
        return (
            "composed("
            + ",".join(optimizer.name() for optimizer in self._optimizers)
            + ")"
        )

    def capabilities(self) -> AdapterCapabilities:
        supported = frozenset().union(
            *(optimizer.capabilities().supported for optimizer in self._optimizers)
        )
        return AdapterCapabilities(supported)

    def ask(
        self, parent: CandidateVersion, context: dict[str, Any]
    ) -> CandidateProposal:
        current = parent
        changed: list[str] = []
        required: set[str] = set()
        self._last_proposals = []
        seen_fields: set[str] = set()
        for optimizer in self._optimizers:
            optimizer_context = dict(context)
            if self._budget_allocations:
                optimizer_context["budget_allocation_micro_usd"] = (
                    self._budget_allocations[optimizer.name()]
                )
            proposal = optimizer.ask(current, optimizer_context)
            if self._require_disjoint_fields:
                overlap = seen_fields & set(proposal.changed_fields)
                if overlap:
                    raise ValueError(f"optimizer field overlap: {sorted(overlap)}")
                seen_fields.update(proposal.changed_fields)
            proposal.require_capabilities(optimizer.capabilities())
            self._last_proposals.append(proposal)
            required.update(proposal.required_capabilities)
            for field in proposal.changed_fields:
                if field not in changed:
                    changed.append(field)
            current = compose_candidate(current, proposal)
        final_diff = {field: current.to_payload()[field] for field in changed}
        return CandidateProposal(
            optimizer_source=self.name(),
            parent_hash=parent.hash,
            changed_fields=tuple(changed),
            config_diff=final_diff,
            required_capabilities=frozenset(required),
            cost_breakdown=_merge_cost_coverage(self._last_proposals),
        )

    def tell(self, proposal: CandidateProposal, report: EvaluationReport) -> None:
        for subproposal, optimizer in zip(self._last_proposals, self._optimizers):
            optimizer.tell(subproposal, report)
