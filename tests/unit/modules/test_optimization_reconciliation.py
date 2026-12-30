"""F02 domain: feedback-intent reconciliation decisions (no SDK, no DB).

The decision table comes from FOLLOWUP_MDD (TELL_PENDING/TOLD rows): a
matching terminal upstream trial is TOLD, a clearly undelivered pending
notification is sent by the owner exactly once, and any mismatch or
unknown state is held for reconciliation without resending or promoting.
"""

from __future__ import annotations

from optimizer_platform.modules.optimization.domain import (
    best_told_candidate,
    decide_feedback_action,
)


def test_pending_intent_with_running_upstream_is_sent_by_owner() -> None:
    assert (
        decide_feedback_action(
            intent_state="TELL_PENDING",
            intent_value=0.85,
            upstream_state="RUNNING",
            upstream_value=None,
        )
        == "SEND"
    )


def test_pending_intent_matches_completed_upstream_value() -> None:
    assert (
        decide_feedback_action(
            intent_state="TELL_PENDING",
            intent_value=0.85,
            upstream_state="COMPLETE",
            upstream_value=0.85,
        )
        == "TOLD"
    )


def test_valueless_failure_intent_matches_failed_upstream() -> None:
    assert (
        decide_feedback_action(
            intent_state="TELL_PENDING",
            intent_value=None,
            upstream_state="FAIL",
            upstream_value=None,
        )
        == "TOLD"
    )


def test_zero_value_is_never_confused_with_valueless_failure() -> None:
    # A numeric 0.0 notification must not reconcile against a valueless FAIL,
    # and a valueless intent must not reconcile against a completed 0.0.
    assert (
        decide_feedback_action(
            intent_state="TELL_PENDING",
            intent_value=0.0,
            upstream_state="FAIL",
            upstream_value=None,
        )
        == "RECONCILE"
    )
    assert (
        decide_feedback_action(
            intent_state="TELL_PENDING",
            intent_value=None,
            upstream_state="COMPLETE",
            upstream_value=0.0,
        )
        == "RECONCILE"
    )
    assert (
        decide_feedback_action(
            intent_state="TELL_PENDING",
            intent_value=0.0,
            upstream_state="COMPLETE",
            upstream_value=0.0,
        )
        == "TOLD"
    )


def test_value_mismatch_is_reconcile_without_resend() -> None:
    assert (
        decide_feedback_action(
            intent_state="TELL_PENDING",
            intent_value=0.85,
            upstream_state="COMPLETE",
            upstream_value=0.5,
        )
        == "RECONCILE"
    )


def test_told_intent_recheck_is_idempotent_only_on_match() -> None:
    assert (
        decide_feedback_action(
            intent_state="TOLD",
            intent_value=0.85,
            upstream_state="COMPLETE",
            upstream_value=0.85,
        )
        == "TOLD"
    )
    # Delivered but the upstream no longer shows the committed state: hold.
    assert (
        decide_feedback_action(
            intent_state="TOLD",
            intent_value=0.85,
            upstream_state="RUNNING",
            upstream_value=None,
        )
        == "RECONCILE"
    )
    assert (
        decide_feedback_action(
            intent_state="RECONCILE",
            intent_value=0.85,
            upstream_state="COMPLETE",
            upstream_value=0.85,
        )
        == "RECONCILE"
    )


def test_unknown_upstream_state_is_reconcile() -> None:
    assert (
        decide_feedback_action(
            intent_state="TELL_PENDING",
            intent_value=0.85,
            upstream_state="UNKNOWN",
            upstream_value=None,
        )
        == "RECONCILE"
    )


def test_best_told_candidate_prefers_higher_value_then_earlier_number() -> None:
    entries = [(0.5, 1, "h1"), (0.85, 0, "h0"), (0.85, 2, "h2")]
    assert best_told_candidate(entries) == (0.85, 0, "h0")
    assert best_told_candidate([(0.2, 3, "h3")]) == (0.2, 3, "h3")
    assert best_told_candidate([]) is None
