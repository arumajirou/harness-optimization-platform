from typing import Any

import pytest

from optimizer_platform.bootstrap.fake_experiment import build_experiment_runner
from optimizer_platform.contracts.execution import NOT_APPLICABLE, CostBreakdown
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore
from optimizer_platform.modules.experiments.domain import BudgetError


def _cost(target):
    return CostBreakdown(
        target_agent=target,
        candidate_generation=NOT_APPLICABLE,
        reflection=NOT_APPLICABLE,
        judge=NOT_APPLICABLE,
        retries=NOT_APPLICABLE,
        local_compute=NOT_APPLICABLE,
    )


def _create(store: SqliteStore, experiment_id: str = "e1", **overrides) -> None:
    kwargs: dict[str, Any] = {
        "experiment_id": experiment_id,
        "baseline": {"model_ref": "base", "prompt_ref": "p1"},
        "candidate": {"model_ref": "cheap", "prompt_ref": "p2"},
        "budget_limit": 10_000_000,
        "quality_floor": 0.8,
        "tolerance": 0.0,
        "min_samples": 5,
        "baseline_quality": 0.9,
        "candidate_quality": 0.92,
        "cost_known": True,
        "details": {
            "paired_outcomes": [
                {
                    "task_id": str(i),
                    "baseline": 0.99 if i % 2 == 0 else 1,
                    "candidate": 1,
                    "task_revision": "r1",
                    "baseline_verifier_success": True,
                    "candidate_verifier_success": True,
                }
                for i in range(10)
            ],
            "baseline_outcomes": [
                {
                    "task_id": str(i),
                    "score": 0.99 if i % 2 == 0 else 1,
                    "task_revision": "r1",
                    "success": True,
                }
                for i in range(10)
            ],
            "baseline_cost": _cost(600_000),
            "candidate_cost": _cost(500_000),
            "min_cost_reduction": 0.0,
        },
    }
    kwargs.update(overrides)
    store.create_experiment(**kwargs)


def test_run_persists_trial_and_budget(tmp_path):
    store = SqliteStore(tmp_path / "db.sqlite")
    _create(store)
    result = build_experiment_runner(store, "e1").run("e1")
    assert result.gate_status == "PASS"
    assert result.resumed is False

    trials = store.list_trials("e1")
    assert len(trials) == 1
    assert trials[0]["status"] == "SUCCEEDED"
    assert trials[0]["actual_cost"] == 500_000

    snap = store.budget_snapshot("e1")
    assert snap["settled_total"] == 500_000
    assert snap["open_total"] == 0
    store.close()


def test_restart_recovery_skips_completed(tmp_path):
    db = tmp_path / "db.sqlite"
    store = SqliteStore(db)
    _create(store)
    build_experiment_runner(store, "e1").run("e1")
    store.close()

    # Restart: fresh store and fresh runner (in-memory idempotency is lost).
    store2 = SqliteStore(db)
    result = build_experiment_runner(store2, "e1").run("e1")
    assert result.gate_status == "PASS"
    assert result.resumed is True

    trials = store2.list_trials("e1")
    assert len(trials) == 1  # no duplicate trial
    snap = store2.budget_snapshot("e1")
    assert snap["settled_total"] == 500_000  # not double-charged
    assert snap["open_total"] == 0
    store2.close()


def test_budget_limit_enforced_across_restart(tmp_path):
    db = tmp_path / "db.sqlite"
    store = SqliteStore(db)
    store.create_experiment(
        experiment_id="e2",
        baseline={"model_ref": "b"},
        candidate={"model_ref": "c"},
        budget_limit=400_000,
        quality_floor=0.5,
        tolerance=0.0,
        min_samples=1,
        baseline_quality=0.9,
        candidate_quality=0.95,
    )
    rid = store.add_reservation("e2", 300_000)
    store.settle_reservation("e2", rid, 100_000)
    store.close()

    store2 = SqliteStore(db)
    with pytest.raises(BudgetError):
        store2.add_reservation("e2", 350_000)  # 100k settled + 350k > 400k limit
    rid2 = store2.add_reservation("e2", 300_000)  # 100k + 300k <= 400k
    assert rid2
    store2.close()


def test_unknown_cost_blocks_promotion(tmp_path):
    store = SqliteStore(tmp_path / "db.sqlite")
    _create(store, experiment_id="e2", cost_known=False)
    result = build_experiment_runner(store, "e2").run("e2")
    assert result.gate_status == "INCONCLUSIVE"
    assert "unknown_cost" in result.reasons
    store.close()
