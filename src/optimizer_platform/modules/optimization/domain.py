"""Optimization context: search-space policy, candidate composition, reconciliation."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from optimizer_platform.contracts.candidate import (
    ALLOWED_SEARCH_FIELDS,
    PROTECTED_FIELDS,
    CandidateProposal,
    CandidateVersion,
    ProposalRejected,
    canonical_hash,
)
from optimizer_platform.contracts.reconciliation import FEEDBACK_INTENT_STATES
from optimizer_platform.contracts.study import SearchSpecMismatchError, StudyBinding

# Feedback-intent reconciliation actions (MDD TELL_PENDING/TOLD rows).
FEEDBACK_TOLD = "TOLD"
FEEDBACK_SEND = "SEND"
FEEDBACK_RECONCILE = "RECONCILE"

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


def decide_feedback_action(
    *,
    intent_state: str,
    intent_value: float | None,
    upstream_state: str,
    upstream_value: float | None,
) -> str:
    """Decide what the owner does with a persisted notification intent.

    Returns one of TOLD (already committed upstream, reuse), SEND (clearly
    undelivered, the owner notifies exactly once), or RECONCILE (mismatch or
    unknown state: hold, never resend, never overwrite by guesswork).  A
    valueless failure (None) is kept strictly apart from the numeric 0.0.
    """

    if intent_state not in FEEDBACK_INTENT_STATES:
        return FEEDBACK_RECONCILE
    if intent_state == "RECONCILE":
        # Already held: reconciliation evidence never resurrects a binding.
        return FEEDBACK_RECONCILE
    if upstream_state == "RUNNING" and upstream_value is None:
        # Nothing terminal committed upstream: only a pending intent is
        # clearly undelivered; a TOLD record contradicting RUNNING is held.
        return FEEDBACK_SEND if intent_state == "TELL_PENDING" else FEEDBACK_RECONCILE
    if upstream_state in {"COMPLETE", "FAIL"}:
        if upstream_state == "COMPLETE":
            matched = (
                intent_value is not None
                and upstream_value is not None
                and intent_value == upstream_value
            )
        else:
            matched = intent_value is None and upstream_value is None
        return FEEDBACK_TOLD if matched else FEEDBACK_RECONCILE
    return FEEDBACK_RECONCILE


def best_told_candidate(
    entries: Iterable[tuple[float, int, str]],
) -> tuple[float, int, str] | None:
    """Pick the search's best confirmed trial: highest value, earliest number."""

    best: tuple[float, int, str] | None = None
    for value, number, candidate_hash in entries:
        if best is None or (value, -number) > (best[0], -best[1]):
            best = (value, number, candidate_hash)
    return best


def compose_candidate(
    parent: CandidateVersion, proposal: CandidateProposal
) -> CandidateVersion:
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
    "FEEDBACK_RECONCILE",
    "FEEDBACK_SEND",
    "FEEDBACK_TOLD",
    "PROTECTED_FIELDS",
    "CandidateProposal",
    "CandidateVersion",
    "ProposalRejected",
    "best_told_candidate",
    "compose_candidate",
    "decide_feedback_action",
    "reconcile_study_binding",
    "search_spec_digest",
]
