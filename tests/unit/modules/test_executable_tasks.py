from __future__ import annotations

import pytest

from optimizer_platform.bootstrap.experiment_runner import ExperimentRunner


def test_task_decomposition_applies_limit_and_order() -> None:
    tasks = [{"task_id": "t1"}, {"task_id": "t2"}, {"task_id": "t3"}]

    limited = ExperimentRunner._tasks_for_config(
        {"task_decomposition": {"max_subtasks": 2}}, tasks
    )
    reordered = ExperimentRunner._tasks_for_config(
        {"task_decomposition": {"max_subtasks": 2, "order": [1, 0]}}, tasks
    )

    assert limited == tasks[:2]
    assert reordered == [tasks[1], tasks[0]]


def test_task_decomposition_rejects_non_permutation_order() -> None:
    tasks = [{"task_id": "t1"}, {"task_id": "t2"}]
    with pytest.raises(ValueError, match="permutation"):
        ExperimentRunner._tasks_for_config(
            {"task_decomposition": {"order": [0, 0]}}, tasks
        )
