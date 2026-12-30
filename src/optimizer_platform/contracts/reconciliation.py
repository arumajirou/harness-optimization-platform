"""Boundary DTOs and ports for ask/tell reconciliation (F02).

This module stays SDK-free.  The optimizer integration translates bindings
into upstream trial reads and notifications; persistence implements the
binding store.  A terminal notification is saved as an intent before it is
sent and recorded as TOLD only after the owner observes success; a mismatch
or an unidentifiable trial is held for reconciliation instead of being
resent, re-executed, or promoted.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from optimizer_platform.contracts.candidate import CandidateProposal

TRIAL_BINDING_STATES = frozenset(
    {"ASK_PENDING", "PROPOSED", "TELL_PENDING", "TOLD", "RECONCILE"}
)
FEEDBACK_INTENT_STATES = frozenset({"TELL_PENDING", "TOLD", "RECONCILE"})


@dataclass(frozen=True)
class TrialBinding:
    """One local-trial-to-upstream-trial correspondence record (MDD TrialBinding).

    ``request_id`` is unique within a binding once assigned; ``upstream_number``
    is unique per experiment after assignment.  The complete configuration is
    linked (``candidate_hash``/``trial_id``) before execution starts.
    """

    binding_id: str
    experiment_id: str
    request_id: str | None
    upstream_number: int | None
    proposal_hash: str | None
    candidate_hash: str | None
    trial_id: str | None
    state: str
    revision: int
    created_at: str


@dataclass(frozen=True)
class FeedbackIntent:
    """One planned terminal notification per upstream trial (MDD FeedbackIntent).

    ``value`` None means a valueless failure; it is kept strictly apart from
    the numeric ``0.0``.  ``state`` moves TELL_PENDING -> TOLD after the owner
    observes a committed notification, or -> RECONCILE on a contradiction.
    """

    intent_id: str
    binding_id: str
    upstream_number: int | None
    report_id: str | None
    outcome: str
    value: float | None
    payload_digest: str | None
    state: str
    revision: int
    created_at: str


@dataclass(frozen=True)
class UpstreamTrial:
    """Normalized read of one upstream trial: number, state, committed value."""

    number: int
    state: str  # RUNNING | COMPLETE | FAIL | UNKNOWN
    value: float | None


@dataclass(frozen=True)
class ReconciliationOutcome:
    """Result of one resume reconciliation pass (binding ids + best trial)."""

    told: tuple[str, ...] = ()
    sent: tuple[str, ...] = ()
    held: tuple[str, ...] = ()
    held_candidate_hashes: frozenset[str] = frozenset()
    orphan_upstream_numbers: tuple[int, ...] = ()
    best_candidate_hash: str | None = None
    best_upstream_number: int | None = None
    best_value: float | None = None


@runtime_checkable
class TrialBindingStore(Protocol):
    """Persistence port for reconciliation records; implemented by SqliteStore."""

    def record_trial_binding(
        self,
        *,
        experiment_id: str,
        request_id: str | None = None,
        upstream_number: int | None = None,
        proposal_hash: str | None = None,
        candidate_hash: str | None = None,
        trial_id: str | None = None,
        state: str,
    ) -> TrialBinding: ...

    def list_trial_bindings(self, experiment_id: str) -> list[TrialBinding]: ...

    def update_trial_binding(
        self,
        binding_id: str,
        *,
        expected_revision: int,
        request_id: str | None = None,
        candidate_hash: str | None = None,
        trial_id: str | None = None,
        state: str | None = None,
    ) -> TrialBinding | None: ...

    def record_feedback_intent(
        self,
        *,
        binding_id: str,
        upstream_number: int | None,
        report_id: str | None,
        outcome: str,
        value: float | None,
        payload_digest: str | None,
        state: str,
    ) -> FeedbackIntent: ...

    def get_feedback_intent(self, binding_id: str) -> FeedbackIntent | None: ...

    def set_feedback_intent_state(
        self, intent_id: str, state: str, expected_revision: int
    ) -> FeedbackIntent | None: ...

    def record_confirmation_evaluation(
        self,
        *,
        experiment_id: str,
        candidate_hash: str,
        upstream_number: int | None,
        gate_status: str,
        report_id: str | None,
    ) -> str: ...

    def list_confirmation_evaluations(
        self, experiment_id: str
    ) -> list[dict[str, Any]]: ...


@runtime_checkable
class TrialReconciler(Protocol):
    """Resume/reconcile capability exposed separately from the ask/tell port."""

    def attach_trial_binding(
        self,
        *,
        experiment_id: str,
        request_id: str,
        trial_id: str,
        candidate_hash: str,
        proposal: CandidateProposal,
    ) -> TrialBinding | None: ...

    def reconcile(
        self, binding_store: TrialBindingStore, experiment_id: str
    ) -> ReconciliationOutcome: ...
