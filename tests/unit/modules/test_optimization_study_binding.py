"""F01 domain: search-spec digest and binding reconciliation (no SDK, no DB)."""

from __future__ import annotations

from typing import Any

import pytest

from optimizer_platform.contracts.study import SearchSpecMismatchError, StudyBinding
from optimizer_platform.modules.optimization.domain import (
    reconcile_study_binding,
    search_spec_digest,
)


def _binding(**overrides) -> StudyBinding:
    data: dict[str, Any] = {
        "binding_id": "b1",
        "experiment_id": "e",
        "optimizer_id": "optuna",
        "storage_ref": "sqlite:///optuna.sqlite",
        "study_name": "harness-e",
        "search_digest": "d" * 64,
        "sdk_version": "5.1.0",
        "revision": 1,
        "created_at": "2026-12-28T00:00:00+00:00",
    }
    data.update(overrides)
    return StudyBinding(**data)


def test_search_digest_is_key_order_insensitive() -> None:
    assert search_spec_digest({"a": 1, "b": 2}) == search_spec_digest({"b": 2, "a": 1})


def test_search_digest_separates_semantic_changes() -> None:
    base = {"parameter": "max_attempts", "low": 1, "high": 8}
    changed = {"parameter": "max_attempts", "low": 2, "high": 8}
    assert search_spec_digest(base) != search_spec_digest(changed)
    assert search_spec_digest({"choices": ["a", "b"]}) != search_spec_digest(
        {"choices": ["b", "a"]}
    )


def test_reconcile_accepts_the_matching_spec() -> None:
    reconcile_study_binding(
        _binding(),
        study_name="harness-e",
        storage_ref="sqlite:///optuna.sqlite",
        search_digest="d" * 64,
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("study_name", "other"),
        ("storage_ref", "sqlite:///other.sqlite"),
        ("search_digest", "e" * 64),
    ],
)
def test_reconcile_rejects_any_spec_mismatch(field: str, value: str) -> None:
    with pytest.raises(SearchSpecMismatchError):
        reconcile_study_binding(
            _binding(**{field: value}),
            study_name="harness-e",
            storage_ref="sqlite:///optuna.sqlite",
            search_digest="d" * 64,
        )
