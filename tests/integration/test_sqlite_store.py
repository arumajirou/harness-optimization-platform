import pytest

from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore
from optimizer_platform.modules.experiments.domain import TrialError
from optimizer_platform.modules.registry.domain import Deployment, PromotionConflict


def test_sqlite_deployment_cas(tmp_path):
    store = SqliteStore(tmp_path / "db.sqlite")
    d = store.load_deployment()
    assert d.generation == 0
    d.promote("h1", evaluated_hash="h1", expected_generation=0)
    store.save_deployment(d, expected_generation=0)

    reloaded = store.load_deployment()
    assert reloaded.active_hash == "h1"
    assert reloaded.generation == 1

    stale = Deployment(active_hash="h1", previous_hash=None, generation=0)
    with pytest.raises(PromotionConflict):
        store.save_deployment(stale, expected_generation=0)
    store.close()


def test_sqlite_trial_idempotency(tmp_path):
    store = SqliteStore(tmp_path / "db.sqlite")
    store.insert_trial("t1", "e1", "h", "r1", 1, "key-1", "RUNNING", 100)
    store.finalize_trial("t1", "SUCCEEDED", 100)
    assert store.completed_idempotency_keys("e1") == {"key-1"}
    store.close()


def test_sqlite_trial_cannot_be_finalized_twice(tmp_path):
    store = SqliteStore(tmp_path / "immutable-trial.sqlite")
    store.insert_trial("t1", "e1", "h", "r1", 1, "key-1", "RUNNING", 100)
    store.finalize_trial("t1", "SUCCEEDED", 100)
    with pytest.raises(TrialError):
        store.finalize_trial("t1", "FAILED", 200)
    with pytest.raises(TrialError):
        store.finalize_trial("t1", "SUCCEEDED", 100)
    trial = store.list_trials("e1")[0]
    assert trial["status"] == "SUCCEEDED"
    assert trial["actual_cost"] == 100
    store.close()