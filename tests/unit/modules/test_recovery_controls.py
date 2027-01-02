"""P09 recovery controls r01..r04: fail-closed recovery invariants (CAS + persistence)."""

from __future__ import annotations

from pathlib import Path

import pytest

from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore
from optimizer_platform.modules.registry.domain import Deployment, PromotionConflict

_A = "a" * 64
_B = "b" * 64


def _store(tmp_path: Path) -> SqliteStore:
    return SqliteStore(tmp_path / "recovery.sqlite")


# r01 stale-generation rollback fails closed and leaves deployment unchanged.
def test_r01_stale_generation_rollback(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.save_deployment(Deployment(active_hash=_A, previous_hash=None, generation=1), 0)
    store.save_deployment(Deployment(active_hash=_B, previous_hash=_A, generation=2), 1)
    before = store.load_deployment()
    with pytest.raises(PromotionConflict):
        store.rollback(expected_generation=0)
    after = store.load_deployment()
    assert (after.active_hash, after.generation) == (before.active_hash, before.generation)
    store.close()


# r02 rollback without a previous version is rejected, state untouched.
def test_r02_rollback_without_previous(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.save_deployment(Deployment(active_hash=_A, previous_hash=None, generation=1), 0)
    before = store.load_deployment()
    with pytest.raises(ValueError):
        store.rollback()
    assert store.load_deployment().active_hash == before.active_hash
    store.close()


# r03 promotion CAS race: wrong expected generation never activates.
def test_r03_promotion_cas_race(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.save_deployment(Deployment(active_hash=_A, previous_hash=None, generation=1), 0)
    with pytest.raises(PromotionConflict):
        store.save_deployment(Deployment(active_hash=_B, previous_hash=_A, generation=2), 0)
    assert store.load_deployment().active_hash == _A
    store.close()


# r04 checkpoint persistence: deployment state survives close/reopen.
def test_r04_checkpoint_persistence(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.save_deployment(Deployment(active_hash=_A, previous_hash=None, generation=1), 0)
    store.save_deployment(Deployment(active_hash=_B, previous_hash=_A, generation=2), 1)
    store.close()
    reopened = SqliteStore(tmp_path / "recovery.sqlite")
    deployment = reopened.load_deployment()
    assert deployment.active_hash == _B
    assert deployment.generation == 2
    reopened.close()