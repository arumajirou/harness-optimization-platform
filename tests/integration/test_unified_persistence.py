import sqlite3
import threading

import pytest

from optimizer_platform.contracts.candidate import CandidateVersion
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.execution import NOT_APPLICABLE, CostBreakdown
from optimizer_platform.contracts.ports import CandidateRegistry
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore
from optimizer_platform.modules.experiments.domain import BudgetError
from optimizer_platform.modules.registry.domain import CandidateModified


def _create(store, experiment_id="e1", budget=1_000):
    store.create_experiment(
        experiment_id=experiment_id,
        baseline={"model_ref": "base"},
        candidate={"model_ref": "candidate"},
        budget_limit=budget,
        quality_floor=0.5,
        tolerance=0.0,
        min_samples=2,
        baseline_quality=0.5,
        candidate_quality=0.5,
    )


def test_reserve_trial_rolls_back_reservation_when_trial_insert_fails(tmp_path):
    store = SqliteStore(tmp_path / "atomic-reserve-trial.sqlite")
    _create(store, budget=1_000)
    spec = store.get_experiment("e1")
    store.insert_trial(
        "duplicate", "e1", spec["candidate_hash"], "r1", 1, "existing-key", "RUNNING", 1
    )
    with pytest.raises(sqlite3.IntegrityError):
        store.reserve_trial(
            experiment_id="e1",
            amount_micro_usd=100,
            trial_id="duplicate",
            candidate_hash=spec["candidate_hash"],
            task_revision="r1",
            environment_revision="env-1",
            attempt=1,
            idempotency_key="new-key",
            status="RUNNING",
        )
    snapshot = store.budget_snapshot("e1")
    assert snapshot["open_total"] == 0
    assert snapshot["open_reservations"] == []
    assert len(store.list_trials("e1")) == 1
    store.close()


def test_sqlite_reservations_are_atomic_across_connections(tmp_path):
    db = tmp_path / "db.sqlite"
    first = SqliteStore(db)
    second = SqliteStore(db)
    _create(first, budget=1_000)
    errors = []

    def worker(store):
        try:
            store.reserve("e1", 600)
        except BudgetError as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(store,)) for store in (first, second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(errors) == 1
    assert first.budget_snapshot("e1")["open_total"] == 600
    first.close()
    second.close()


def test_sqlite_settlement_checks_total_before_commit(tmp_path):
    store = SqliteStore(tmp_path / "db.sqlite")
    _create(store, budget=100)
    first = store.reserve("e1", 80)
    second = store.reserve("e1", 20)
    with pytest.raises(BudgetError):
        store.settle(first, 90)
    snapshot = store.budget_snapshot("e1")
    assert snapshot["settled_total"] == 0
    assert snapshot["open_total"] == 100
    assert set(snapshot["open_reservations"]) == {first, second}
    store.close()


def test_evaluation_evidence_survives_restart(tmp_path):
    db = tmp_path / "db.sqlite"
    store = SqliteStore(db)
    _create(store)
    report = EvaluationReport(
        gate_status="INCONCLUSIVE",
        reasons=("paired_evidence_required",),
        candidate_cost=CostBreakdown(
            target_agent=10,
            candidate_generation=NOT_APPLICABLE,
            reflection=NOT_APPLICABLE,
            judge=NOT_APPLICABLE,
            retries=NOT_APPLICABLE,
            local_compute=NOT_APPLICABLE,
        ),
    )
    store.save_evaluation("e1", "candidate-hash", report)
    store.close()
    reopened = SqliteStore(db)
    loaded = reopened.get_evaluation("e1", "candidate-hash")
    assert loaded is not None
    assert loaded.gate_status == "INCONCLUSIVE"
    assert loaded.reasons == ("paired_evidence_required",)
    assert loaded.candidate_cost.total() == 10
    reopened.close()


def test_sqlite_store_satisfies_candidate_registry_port(tmp_path):
    store = SqliteStore(tmp_path / "registry-port.sqlite")
    version = CandidateVersion(config={"model_ref": "m", "reasoning_policy": {"budget": 2}})
    store.register(version)
    assert isinstance(store, CandidateRegistry)
    loaded = store.get(version.hash)
    assert loaded is not None
    assert loaded.to_payload() == version.to_payload()
    store.close()


def test_initial_candidate_promotion_requires_passing_evaluation(tmp_path):
    store = SqliteStore(tmp_path / "initial-candidate.sqlite")
    _create(store)
    spec = store.get_experiment("e1")

    with pytest.raises(ValueError, match="passing evaluation"):
        store.promote(spec["candidate_hash"], spec["candidate_hash"], 0)

    deployment = store.promote(spec["baseline_hash"], spec["baseline_hash"], 0)
    assert deployment.active_hash == spec["baseline_hash"]
    store.close()


def test_active_deployment_promotion_requires_passing_evaluation(tmp_path):
    store = SqliteStore(tmp_path / "evaluated-promotion.sqlite")
    _create(store)
    spec = store.get_experiment("e1")
    baseline = store.get(spec["baseline_hash"])
    candidate = store.get(spec["candidate_hash"])
    store.register(baseline)
    store.register(candidate)
    store.promote(baseline.hash, baseline.hash, 0)

    with pytest.raises(ValueError, match="passing evaluation"):
        store.promote(candidate.hash, candidate.hash, 1)
    store.save_evaluation(
        "e1", candidate.hash, EvaluationReport(gate_status="INCONCLUSIVE")
    )
    with pytest.raises(ValueError, match="passing evaluation"):
        store.promote(candidate.hash, candidate.hash, 1)

    store.save_evaluation(
        "e1",
        candidate.hash,
        EvaluationReport(
            gate_status="PASS",
            candidate_hash=candidate.hash,
            evidence_id="evidence-candidate",
            task_revision="r1",
            environment_revision="env-1",
        ),
    )
    deployment = store.promote(candidate.hash, candidate.hash, 1)
    assert deployment.active_hash == candidate.hash
    store.close()


def test_registry_promotion_requires_registered_exact_hash(tmp_path):
    store = SqliteStore(tmp_path / "db.sqlite")
    with pytest.raises(KeyError):
        store.promote("missing", "missing", 0)
    version = CandidateVersion(config={"model_ref": "m"})
    store.register(version)
    with pytest.raises(CandidateModified):
        store.promote(version.hash, "0" * 64, 0)
    store.save_evaluation(
        "e1",
        version.hash,
        EvaluationReport(
            gate_status="PASS",
            candidate_hash=version.hash,
            evidence_id="evidence-registry",
            task_revision="r1",
            environment_revision="env-1",
        ),
    )
    deployment = store.promote(version.hash, version.hash, 0)
    assert deployment.active_hash == version.hash
    store.close()
