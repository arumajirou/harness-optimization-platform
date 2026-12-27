"""Common contract for optimizers behind an injected client boundary.

The client is intentionally not imported here.  A passing fake-client contract
explains only the platform adapter contract; it is not evidence that a real OSS
SDK or CLI has been installed or called.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from optimizer_platform.contracts.candidate import (
    PROTECTED_FIELDS,
    CandidateProposal,
    CandidateVersion,
)
from optimizer_platform.contracts.capabilities import AdapterCapabilities
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.execution import CostBreakdown


class ClientOptimizer:
    """Translate an injected client's mapping into an immutable proposal."""

    source = "injected"

    def __init__(
        self,
        client: Any,
        *,
        capabilities: AdapterCapabilities | None = None,
        cost_breakdown: CostBreakdown | None = None,
    ) -> None:
        if not callable(getattr(client, "propose", None)):
            raise TypeError("client must provide a callable propose method")
        self._client = client
        self._capabilities = capabilities or AdapterCapabilities()
        self._cost_breakdown = cost_breakdown if cost_breakdown is not None else CostBreakdown()
        self._proposals: dict[int, CandidateProposal] = {}

    def name(self) -> str:
        return self.source

    def capabilities(self) -> AdapterCapabilities:
        return self._capabilities

    def ask(self, parent: CandidateVersion, context: dict[str, Any]) -> CandidateProposal:
        if not isinstance(context, dict):
            raise TypeError("context must be a dict")
        protected = PROTECTED_FIELDS & set(context)
        if protected:
            raise ValueError(f"optimizer context contains protected fields: {sorted(protected)}")
        result = self._client.propose(parent, dict(context))
        if not isinstance(result, Mapping):
            raise TypeError("client propose must return a configuration mapping")
        config_diff = dict(result)
        proposal = CandidateProposal(
            optimizer_source=self.name(),
            parent_hash=parent.hash,
            changed_fields=tuple(config_diff),
            config_diff=config_diff,
            required_capabilities=frozenset(),
            cost_breakdown=self._cost_breakdown,
        )
        # Keep a strong reference so id-based ownership cannot be reused while
        # a proposal is still awaiting feedback.
        self._proposals[id(proposal)] = proposal
        return proposal

    def tell(self, proposal: CandidateProposal, report: EvaluationReport) -> None:
        if self._proposals.get(id(proposal)) is not proposal:
            raise ValueError("proposal was not created by this optimizer")
        feedback = getattr(self._client, "tell", None)
        if not callable(feedback):
            raise NotImplementedError(
                f"{self.name()} client does not expose feedback; tell is unsupported"
            )
        feedback(proposal, report)
