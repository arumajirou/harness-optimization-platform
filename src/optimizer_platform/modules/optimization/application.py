"""Composition of optimizer adapters without direct deployment writes."""

from __future__ import annotations

from typing import Any, Sequence

from optimizer_platform.contracts.candidate import CandidateProposal, CandidateVersion
from optimizer_platform.contracts.capabilities import AdapterCapabilities
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.ports import Optimizer
from optimizer_platform.contracts.execution import (
    COST_CATEGORIES,
    NOT_APPLICABLE,
    CostBreakdown,
)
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

    def __init__(self, optimizers: Sequence[Optimizer]) -> None:
        if not optimizers:
            raise ValueError("at least one optimizer is required")
        self._optimizers = list(optimizers)
        self._last_proposals: list[CandidateProposal] = []

    def name(self) -> str:
        return "composed(" + ",".join(optimizer.name() for optimizer in self._optimizers) + ")"

    def capabilities(self) -> AdapterCapabilities:
        supported = frozenset().union(*(optimizer.capabilities().supported for optimizer in self._optimizers))
        return AdapterCapabilities(supported)

    def ask(self, parent: CandidateVersion, context: dict[str, Any]) -> CandidateProposal:
        current = parent
        changed: list[str] = []
        required: set[str] = set()
        self._last_proposals = []
        for optimizer in self._optimizers:
            proposal = optimizer.ask(current, context)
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
