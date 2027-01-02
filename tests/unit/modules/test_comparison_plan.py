"""F06 (Issue #24): pre-fixed comparison plan boundary.

The ComparisonPlan digest is fixed before the first proposal; any later
change of the underlying experiment data must surface as a digest mismatch
instead of silently redefining the comparison.  Only synthetic task
identities are used here — no real holdout data is stored.
"""

from __future__ import annotations

import dataclasses

import pytest

from optimizer_platform.modules.evaluation.domain import (
    ComparisonPlan,
    GatePolicy,
    split_task_digest,
    task_identity_duplicates,
)


def _tasks():
    return [
        {"task_id": "v1", "revision": "r1", "split": "validation"},
        {"task_id": "v2", "revision": "r1", "split": "validation"},
        {"task_id": "h1", "revision": "r1", "split": "test"},
        {"task_id": "h2", "revision": "r1", "split": "test"},
    ]


def _policy():
    return GatePolicy(quality_floor=0.5, tolerance=0.0, min_samples=2)


def _plan(tasks=None):
    return ComparisonPlan.from_experiment(
        baseline_hash="base-hash",
        tasks=tasks if tasks is not None else _tasks(),
        verifier_digest="verifier-1",
        policy=_policy(),
        selection_rule="validation_argmax",
    )


def test_plan_digest_is_deterministic_and_split_aware():
    plan = _plan()
    assert plan.matches(_plan())
    assert plan.plan_digest() == _plan().plan_digest()
    assert plan.sample_plan == (("test", 2), ("validation", 2))

    changed = _tasks()
    changed[2]["revision"] = "r2"
    other = _plan(changed)
    assert not plan.matches(other)
    assert plan.holdout_digest != other.holdout_digest
    assert split_task_digest(_tasks(), "test") != split_task_digest(changed, "test")
    assert split_task_digest(_tasks(), "validation") == split_task_digest(_tasks(), "validation")


def test_duplicate_task_identities_are_rejected_by_the_plan():
    duplicated = _tasks() + [{"task_id": "v1", "revision": "r1", "split": "validation"}]
    assert task_identity_duplicates(duplicated) == [("v1", "r1")]
    assert task_identity_duplicates(_tasks()) == []
    with pytest.raises(ValueError, match="duplicate"):
        _plan(duplicated)


def test_plan_is_frozen_before_the_first_proposal():
    plan = _plan()
    with pytest.raises(dataclasses.FrozenInstanceError):
        plan.holdout_digest = "tampered"  # type: ignore[misc]
    # Unchanged experiment data still matches after the proposal/run.
    assert plan.matches(_plan())


def test_policy_and_verifier_changes_change_the_plan_digest():
    plan = _plan()
    assert not plan.matches(
        ComparisonPlan.from_experiment(
            baseline_hash="base-hash",
            tasks=_tasks(),
            verifier_digest="verifier-2",
            policy=_policy(),
            selection_rule="validation_argmax",
        )
    )
    assert not plan.matches(
        ComparisonPlan.from_experiment(
            baseline_hash="base-hash",
            tasks=_tasks(),
            verifier_digest="verifier-1",
            policy=GatePolicy(quality_floor=0.6, tolerance=0.0, min_samples=2),
            selection_rule="validation_argmax",
        )
    )
    assert not plan.matches(
        ComparisonPlan.from_experiment(
            baseline_hash="other-baseline",
            tasks=_tasks(),
            verifier_digest="verifier-1",
            policy=_policy(),
            selection_rule="validation_argmax",
        )
    )