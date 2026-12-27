from __future__ import annotations

from optimizer_platform.contracts.execution import ExecutionRequest, ExecutionResult
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore


def _store(tmp_path):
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
    request = ExecutionRequest(
        config_hash="c" * 64,
        task_revision="r1",
        environment_revision="env-1",
        idempotency_key="key-1",
        config={"model_ref": "m"},
        task={"task_id": "t1", "revision": "r1"},
        verifier_revision="verifier-1",
    )
    assert request.config == {"model_ref": "m"}
    assert request.task["task_id"] == "t1"
    assert request.verifier_revision == "verifier-1"


def test_execution_result_carries_trusted_config_identity() -> None:
    result = ExecutionResult(config_hash="c" * 64, config={"model_ref": "m"})
    assert result.config == {"model_ref": "m"}


def test_sqlite_reservation_atomically_persists_execution_intent(tmp_path) -> None:
    store = _store(tmp_path)
    request = ExecutionRequest(
        config_hash="c" * 64,
        task_revision="r1",
        environment_revision="env-1",
        idempotency_key="key-1",
        config={"model_ref": "m"},
        task={"task_id": "t1", "revision": "r1"},
        verifier_revision="verifier-1",
    )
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
    assert store.get_execution_intent("key-1").dispatch_state == "DISPATCHED"
    store.close()
