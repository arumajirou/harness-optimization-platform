"""Task catalog context: snapshots and split visibility rules."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class TaskSnapshot:
    task_id: str
    revision: str
    split: str  # "train" | "validation" | "test"
    input_ref: str
    verifier_ref: str
    environment_digest: str


def visible_to_optimizer(snapshot: TaskSnapshot) -> bool:
    """Hidden/test splits are never exposed to the optimizer."""
    return snapshot.split != "test"


def select_tasks_for_config(
    config: Mapping[str, Any] | None, tasks: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Select and order tasks without changing the caller's list.

    The local execution adapters can use this pure selector while a multi-task
    executor remains an explicitly separate capability.
    """

    decomposition = (config or {}).get("task_decomposition")
    if decomposition is None:
        return tasks
    if not isinstance(decomposition, Mapping):
        raise ValueError("task_decomposition must be a mapping")  # noqa: TRY004
    maximum = decomposition.get("max_subtasks", len(tasks))
    if isinstance(maximum, bool) or not isinstance(maximum, int) or maximum < 1:
        raise ValueError("task_decomposition.max_subtasks must be positive")
    selected = tasks[:maximum]
    order = decomposition.get("order")
    if order is not None:
        if (
            not isinstance(order, (list, tuple))
            or any(
                isinstance(index, bool) or not isinstance(index, int) for index in order
            )
            or sorted(order) != list(range(len(selected)))
        ):
            raise ValueError(
                "task_decomposition.order must be a permutation of selected tasks"
            )
        selected = [selected[index] for index in order]
    return selected
