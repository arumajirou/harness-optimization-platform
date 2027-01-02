from __future__ import annotations

from dataclasses import replace

import pytest

from optimizer_platform.contracts.execution import (
    ExecutionIntent,
    ExecutionRequest,
    ExecutionResult,
)
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore


def _request() -> ExecutionRequest:
    return ExecutionRequest(
        config_hash="c" * 64,
        task_revision="r1",
        environment_revision="env-1",
        idempotency_key="key-1",
        config={"model_ref": "m"},
        task={"task_id": "t1", "revision": "r1"},
        verifier_revision="verifier-1",
    )


def _store(tmp_path) -> SqliteStore:
    store = SqliteStore(tmp_path / "intent.sqlite")
    store.create_experiment(
        experiment_id="e",
        baseline={"model_ref": "base"},
        candidate={"model_ref": "candidate"},
        budget_limit=10_000_000,
        quality_floor=0.5,
        tolerance=0.0,
        min_samples=2,
        baseline_quality=1.0,
        candidate_quality=1.0,
    )
    return store


def test_execution_request_carries_executable_identity() -> None:
    request = _request()

    assert request.config == {"model_ref": "m"}
    assert request.task is not None
    assert request.task["task_id"] == "t1"
    assert request.verifier_revision == "verifier-1"


def test_execution_result_carries_trusted_config_identity() -> None:
    result = ExecutionResult(config_hash="c" * 64, config={"model_ref": "m"})

    assert result.config == {"model_ref": "m"}


def test_execution_intent_validates_state_and_reservation_identity() -> None:
    request = replace(_request(), reservation_id="reservation-1")
    intent = ExecutionIntent(
        experiment_id="e",
        trial_id="trial-1",
        reservation_id="reservation-1",
        request=request,
    )

    assert intent.dispatch_state == "PENDING"
    with pytest.raises(ValueError, match="reservation mismatch"):
        ExecutionIntent(
            experiment_id="e",
            trial_id="trial-1",
            reservation_id="other",
            request=request,
        )
    with pytest.raises(ValueError, match="invalid execution intent state"):
        ExecutionIntent(
            experiment_id="e",
            trial_id="trial-1",
            reservation_id="reservation-1",
            request=request,
            dispatch_state="unknown",
        )


def test_sqlite_reservation_atomically_persists_execution_intent(tmp_path) -> None:
    store = _store(tmp_path)
    request = _request()

    reservation = store.reserve_trial(
        experiment_id="e",
        amount_micro_usd=1_000,
        trial_id="trial-1",
        candidate_hash=request.config_hash,
        task_revision="r1",
        environment_revision="env-1",
        attempt=1,
        idempotency_key="key-1",
        request=request,
    )

    intent = store.get_execution_intent("key-1")
    assert intent is not None
    assert intent.reservation_id == reservation
    assert intent.request.config == {"model_ref": "m"}
    assert intent.dispatch_state == "PENDING"

    store.mark_execution_intent("key-1", "DISPATCHED")
    redispatched = store.get_execution_intent("key-1")
    assert redispatched is not None
    assert redispatched.dispatch_state == "DISPATCHED"

    # Use the real DTO so persistence sees the same complete cost contract as
    # executable adapters.
    from optimizer_platform.contracts.execution import CostBreakdown

    result = ExecutionResult(
        config_hash=request.config_hash,
        task_revision="r1",
        environment_revision="env-1",
        idempotency_key="key-1",
        reservation_id=reservation,
        cost_breakdown=CostBreakdown.from_total(0),
        terminal_status="FAILED",
        billing_state="UNKNOWN",
    )
    store.save_execution("e", result)
    uncertain = store.get_execution_intent("key-1")
    assert uncertain is not None
    assert uncertain.dispatch_state == "UNCERTAIN"
    store.close()


def test_start_failure_and_restart_update_durable_intent(tmp_path) -> None:
    store = _store(tmp_path)
    request = _request()
    reservation = store.reserve_trial(
        experiment_id="e",
        amount_micro_usd=1_000,
        trial_id="trial-1",
        candidate_hash=request.config_hash,
        task_revision="r1",
        environment_revision="env-1",
        attempt=1,
        idempotency_key="key-1",
        request=request,
    )
    assert reservation

    store.record_start_failure("trial-1")
    failed_intent = store.get_execution_intent("key-1")
    assert failed_intent is not None
    assert failed_intent.dispatch_state == "START_FAILED"

    replacement = store.restart_trial("trial-1", 1_000)
    intent = store.get_execution_intent("key-1")
    assert intent is not None
    assert intent.dispatch_state == "PENDING"
    assert intent.reservation_id == replacement
    assert intent.request.reservation_id == replacement
    store.close()
