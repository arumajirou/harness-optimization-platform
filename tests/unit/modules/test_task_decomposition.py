from __future__ import annotations

import importlib

import pytest


def test_task_decomposition_limits_and_orders_tasks() -> None:
    domain = importlib.import_module("optimizer_platform.modules.tasks.domain")
    tasks = [{"task_id": "a"}, {"task_id": "b"}, {"task_id": "c"}]

    selected = domain.select_tasks_for_config(
        {"task_decomposition": {"max_subtasks": 2, "order": [1, 0]}}, tasks
    )

    assert selected == [tasks[1], tasks[0]]
    assert domain.select_tasks_for_config({}, tasks) == tasks


def test_task_decomposition_rejects_an_invalid_order() -> None:
    domain = importlib.import_module("optimizer_platform.modules.tasks.domain")
    tasks = [{"task_id": "a"}, {"task_id": "b"}]

    with pytest.raises(ValueError, match="permutation"):
        domain.select_tasks_for_config(
            {"task_decomposition": {"order": [0, 0]}}, tasks
        )
