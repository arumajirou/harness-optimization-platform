"""F01 persistence: study_bindings rows, convergence, uniqueness, migration."""

from __future__ import annotations

import threading

import pytest

from optimizer_platform.contracts.study import StudyBinding
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore

_STORAGE = "sqlite:///optuna.sqlite"


def test_bind_and_get_roundtrip(tmp_path) -> None:
    store = SqliteStore(tmp_path / "platform.sqlite")
    try:
        assert store.get_study_binding("e", "optuna") is None
        binding = store.bind_study(
            "e", "optuna", _STORAGE, "harness-e", "d" * 64, sdk_version="5.1.0"
        )
        assert isinstance(binding, StudyBinding)
        assert binding.revision == 1
        assert binding.created_at
        assert store.get_study_binding("e", "optuna") == binding
        assert store.get_study_binding("e", "opik") is None
    finally:
        store.close()


def test_rebind_converges_on_the_stored_row(tmp_path) -> None:
    store = SqliteStore(tmp_path / "platform.sqlite")
    try:
        first = store.bind_study("e", "optuna", _STORAGE, "harness-e", "d1")
        second = store.bind_study("e", "optuna", _STORAGE, "harness-e", "d1")
        assert first.binding_id == second.binding_id
        # A conflicting rebind for the same pair still converges on the row.
        third = store.bind_study("e", "optuna", _STORAGE, "harness-e", "d2")
        assert third.binding_id == first.binding_id
    finally:
        store.close()


def test_concurrent_initialization_converges_on_one_binding(tmp_path) -> None:
    store = SqliteStore(tmp_path / "platform.sqlite")
    results: list[StudyBinding] = []
    errors: list[BaseException] = []
    barrier = threading.Barrier(4)

    def worker() -> None:
        try:
            barrier.wait(timeout=30)
            results.append(
                store.bind_study("e", "optuna", _STORAGE, "harness-e", "d" * 64)
            )
        except BaseException as exc:  # pragma: no cover - surfaced by the assert  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    store.close()

    assert not errors
    assert len(results) == 4
    assert len({binding.binding_id for binding in results}) == 1


def test_two_connections_on_one_file_converge(tmp_path) -> None:
    path = tmp_path / "platform.sqlite"
    first = SqliteStore(path)
    second = SqliteStore(path)
    try:
        one = first.bind_study("e", "optuna", _STORAGE, "harness-e", "d1")
        two = second.bind_study("e", "optuna", _STORAGE, "harness-e", "d1")
        assert one.binding_id == two.binding_id
    finally:
        first.close()
        second.close()


def test_storage_name_pair_is_unique_across_experiments(tmp_path) -> None:
    store = SqliteStore(tmp_path / "platform.sqlite")
    try:
        store.bind_study("e1", "optuna", _STORAGE, "shared-name", "d1")
        with pytest.raises(ValueError, match="binding conflict"):
            store.bind_study("e2", "optuna", _STORAGE, "shared-name", "d2")
        other = store.bind_study("e2", "optuna", _STORAGE, "harness-e2", "d2")
        assert other.study_name == "harness-e2"
        shared = store.get_study_binding("e1", "optuna")
        assert shared is not None
        assert shared.study_name == "shared-name"
    finally:
        store.close()


def test_binding_table_is_recreated_on_reopen(tmp_path) -> None:
    path = tmp_path / "platform.sqlite"
    store = SqliteStore(path)
    store.bind_study("e", "optuna", _STORAGE, "harness-e", "d1")
    store._conn.execute("DROP TABLE study_bindings")
    store._conn.commit()
    store.close()

    reopened = SqliteStore(path)
    try:
        assert reopened.get_study_binding("e", "optuna") is None
        fresh = reopened.bind_study("e", "optuna", _STORAGE, "harness-e", "d1")
        assert fresh.experiment_id == "e"
    finally:
        reopened.close()
