"""Optimization context: search-space policy and candidate composition."""

from __future__ import annotations

from optimizer_platform.contracts.candidate import (
    ALLOWED_SEARCH_FIELDS,
    PROTECTED_FIELDS,
    CandidateProposal,
    CandidateVersion,
    ProposalRejected,
)

# Re-export the canonical proposal type; do not maintain a competing DTO here.
ALLOWED_PROPOSAL_FIELDS = ALLOWED_SEARCH_FIELDS


def compose_candidate(parent: CandidateVersion, proposal: CandidateProposal) -> CandidateVersion:
    """Apply a proposal to a parent and hash the complete resulting config.

    This function only creates a registry candidate.  It never changes the
    active deployment; promotion remains a separate evaluated operation.
    """

    if proposal.parent_hash != parent.hash:
        raise ValueError("proposal parent_hash does not match parent candidate")
    config = parent.to_payload()
    config.update(proposal.to_payload())
    return CandidateVersion(
        parent_hash=parent.hash,
        optimizer_source=proposal.optimizer_source,
        config=config,
    )


__all__ = [
    "ALLOWED_PROPOSAL_FIELDS",
    "PROTECTED_FIELDS",
    "CandidateProposal",
    "CandidateVersion",
    "ProposalRejected",
    "compose_candidate",
]
