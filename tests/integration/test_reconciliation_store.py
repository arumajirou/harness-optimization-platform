"""F02 persistence: trial_bindings / feedback_intents / confirmation rows.

Covers the MDD data contracts: request IDs unique per binding, upstream
numbers unique after assignment, one terminal notification per upstream
trial, valueless failure (NULL) kept apart from the numeric 0.0, and
expected-revision conflict detection on state updates.
"""

from __future__ import annotations

import sqlite3

import pytest

from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore


def test_trial_binding_roundtrip_and_attach_update(tmp_path) -> None:
    store = SqliteStore(tmp_path / "platform.sqlite")
    try:
        assert store.list_trial_bindings("e") == []
        binding = store.record_trial_binding(
            experiment_id="e",
            upstream_number=3,
            proposal_hash="p" * 64,
            state="ASK_PENDING",
        )
        assert binding.binding_id
        assert binding.revision == 1
        assert binding.created_at
        assert binding.request_id is None
        assert binding.state == "ASK_PENDING"

        updated = store.update_trial_binding(
            binding.binding_id,
            expected_revision=1,
            request_id="e:hash:r1:1",
            trial_id="trial-1",
            candidate_hash="c" * 64,
            state="PROPOSED",
        )
        assert updated is not None
        assert updated.revision == 2
        assert updated.request_id == "e:hash:r1:1"
        assert updated.trial_id == "trial-1"
        assert updated.candidate_hash == "c" * 64
        assert updated.state == "PROPOSED"
        assert store.list_trial_bindings("e") == [updated]
    finally:
        store.close()


def test_update_trial_binding_detects_revision_conflict(tmp_path) -> None:
    store = SqliteStore(tmp_path / "platform.sqlite")
    try:
        binding = store.record_trial_binding(
            experiment_id="e", upstream_number=0, state="ASK_PENDING"
        )
        store.update_trial_binding(
            binding.binding_id, expected_revision=1, state="PROPOSED"
        )
        # A stale writer loses the conflict and must not overwrite.
        stale = store.update_trial_binding(
            binding.binding_id, expected_revision=1, state="TOLD"
        )
        assert stale is None
        current = store.list_trial_bindings("e")[0]
        assert current.state == "PROPOSED"
        assert current.revision == 2
    finally:
        store.close()


def test_upstream_number_is_unique_after_assignment(tmp_path) -> None:
    store = SqliteStore(tmp_path / "platform.sqlite")
    try:
        store.record_trial_binding(
            experiment_id="e", upstream_number=7, state="ASK_PENDING"
        )
        # Unassigned numbers may repeat (NULL is not unique-constrained)...
        store.record_trial_binding(experiment_id="e", state="ASK_PENDING")
        store.record_trial_binding(experiment_id="e", state="ASK_PENDING")
        # ...but an assigned number is unique per experiment.
        with pytest.raises(sqlite3.IntegrityError):
            store.record_trial_binding(
                experiment_id="e", upstream_number=7, state="ASK_PENDING"
            )
        other = store.record_trial_binding(
            experiment_id="other", upstream_number=7, state="ASK_PENDING"
        )
        assert other.experiment_id == "other"
    finally:
        store.close()


def test_request_id_is_unique_once_assigned(tmp_path) -> None:
    store = SqliteStore(tmp_path / "platform.sqlite")
    try:
        one = store.record_trial_binding(
            experiment_id="e", upstream_number=0, state="ASK_PENDING"
        )
        two = store.record_trial_binding(
            experiment_id="e", upstream_number=1, state="ASK_PENDING"
        )
        store.update_trial_binding(one.binding_id, expected_revision=1, request_id="k1")
        with pytest.raises(sqlite3.IntegrityError):
            store.update_trial_binding(
                two.binding_id, expected_revision=1, request_id="k1"
            )
    finally:
        store.close()


def test_feedback_intent_separates_zero_from_valueless_failure(tmp_path) -> None:
    store = SqliteStore(tmp_path / "platform.sqlite")
    try:
        zero_binding = store.record_trial_binding(
            experiment_id="e", upstream_number=0, state="TELL_PENDING"
        )
        fail_binding = store.record_trial_binding(
            experiment_id="e", upstream_number=1, state="TELL_PENDING"
        )
        zero = store.record_feedback_intent(
            binding_id=zero_binding.binding_id,
            upstream_number=0,
            report_id="r0",
            outcome="PASS",
            value=0.0,
            payload_digest="d0",
            state="TELL_PENDING",
        )
        fail = store.record_feedback_intent(
            binding_id=fail_binding.binding_id,
            upstream_number=1,
            report_id=None,
            outcome="INCONCLUSIVE",
            value=None,
            payload_digest=None,
            state="TELL_PENDING",
        )
        assert zero.value == 0.0
        assert fail.value is None
        assert zero.outcome == "PASS"
        assert fail.intent_id != zero.intent_id
    finally:
        store.close()


def test_one_terminal_notification_per_upstream_trial(tmp_path) -> None:
    store = SqliteStore(tmp_path / "platform.sqlite")
    try:
        binding = store.record_trial_binding(
            experiment_id="e", upstream_number=0, state="TELL_PENDING"
        )
        first = store.record_feedback_intent(
            binding_id=binding.binding_id,
            upstream_number=0,
            report_id="r",
            outcome="PASS",
            value=0.5,
            payload_digest="d",
            state="TELL_PENDING",
        )
        # A repeated intent for the same trial converges on the stored row.
        again = store.record_feedback_intent(
            binding_id=binding.binding_id,
            upstream_number=0,
            report_id="r2",
            outcome="FAIL",
            value=None,
            payload_digest="d2",
            state="TELL_PENDING",
        )
        assert again.intent_id == first.intent_id
        assert again.report_id == "r"
    finally:
        store.close()


def test_feedback_intent_state_update_uses_expected_revision(tmp_path) -> None:
    store = SqliteStore(tmp_path / "platform.sqlite")
    try:
        binding = store.record_trial_binding(
            experiment_id="e", upstream_number=0, state="TELL_PENDING"
        )
        intent = store.record_feedback_intent(
            binding_id=binding.binding_id,
            upstream_number=0,
            report_id="r",
            outcome="PASS",
            value=0.5,
            payload_digest="d",
            state="TELL_PENDING",
        )
        told = store.set_feedback_intent_state(
            intent.intent_id, "TOLD", expected_revision=1
        )
        assert told is not None and told.revision == 2 and told.state == "TOLD"
        assert (
            store.set_feedback_intent_state(
                intent.intent_id, "RECONCILE", expected_revision=1
            )
            is None
        )
        persisted = store.get_feedback_intent(binding.binding_id)
        assert persisted is not None
        assert persisted.state == "TOLD"
    finally:
        store.close()


def test_confirmation_evaluations_carry_distinct_ids(tmp_path) -> None:
    store = SqliteStore(tmp_path / "platform.sqlite")
    try:
        first = store.record_confirmation_evaluation(
            experiment_id="e",
            candidate_hash="c" * 64,
            upstream_number=0,
            gate_status="PASS",
            report_id="r",
        )
        second = store.record_confirmation_evaluation(
            experiment_id="e",
            candidate_hash="c" * 64,
            upstream_number=0,
            gate_status="FAIL",
            report_id=None,
        )
        assert first != second
        rows = store.list_confirmation_evaluations("e")
        assert [row["evaluation_id"] for row in rows] == [first, second]
        assert rows[0]["gate_status"] == "PASS"
        assert rows[1]["gate_status"] == "FAIL"
        assert store.list_confirmation_evaluations("other") == []
    finally:
        store.close()


def test_invalid_states_are_rejected(tmp_path) -> None:
    store = SqliteStore(tmp_path / "platform.sqlite")
    try:
        with pytest.raises(ValueError):
            store.record_trial_binding(experiment_id="e", state="NOPE")
        binding = store.record_trial_binding(
            experiment_id="e", upstream_number=0, state="ASK_PENDING"
        )
        with pytest.raises(ValueError):
            store.update_trial_binding(
                binding.binding_id, expected_revision=1, state="NOPE"
            )
        with pytest.raises(ValueError):
            store.record_feedback_intent(
                binding_id=binding.binding_id,
                upstream_number=0,
                report_id=None,
                outcome="PASS",
                value=None,
                payload_digest=None,
                state="NOPE",
            )
    finally:
        store.close()
