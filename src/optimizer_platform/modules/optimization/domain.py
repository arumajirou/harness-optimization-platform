"""Optimization context: search-space policy and candidate composition."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from optimizer_platform.contracts.candidate import (
    ALLOWED_SEARCH_FIELDS,
    PROTECTED_FIELDS,
    CandidateProposal,
    CandidateVersion,
    ProposalRejected,
    canonical_hash,
)
from optimizer_platform.contracts.study import SearchSpecMismatchError, StudyBinding

# Re-export the canonical proposal type; do not maintain a competing DTO here.
ALLOWED_PROPOSAL_FIELDS = ALLOWED_SEARCH_FIELDS


def search_spec_digest(spec: Mapping[str, Any]) -> str:
    """Digest a search spec with the canonical JSON hash.

    Key order is irrelevant; any semantic change yields a different digest.
    """

    return canonical_hash(dict(spec))


def reconcile_study_binding(
    binding: StudyBinding,
    *,
    study_name: str,
    storage_ref: str,
    search_digest: str,
) -> None:
    """Confirm a persisted binding against the current search spec.

    Ownership is decided by the stored spec, never by the study name alone.
    A mismatch means the binding belongs to a different experiment spec and
    must block the rebuild instead of forking a replacement study.
    """

    if (
        binding.study_name != study_name
        or binding.storage_ref != storage_ref
        or binding.search_digest != search_digest
    ):
        raise SearchSpecMismatchError(
            "persisted study binding does not match the current search spec "
            f"(binding study_name={binding.study_name!r} storage_ref={binding.storage_ref!r} "
            f"digest={binding.search_digest!r})"
        )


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
    "reconcile_study_binding",
    "search_spec_digest",
]
