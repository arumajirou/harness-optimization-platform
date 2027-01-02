"""P07: pure DAG planning plus minimal orchestration over an injected runner.

The planner owns waves, writer exclusion and cycle detection; execution,
retry and cancellation semantics live here so the real runner can be
injected by callers without duplicating scheduling logic.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable


class DagCycleError(ValueError):
    """Raised when the task graph contains a dependency cycle."""


@dataclass(frozen=True)
class DagTask:
    id: str
    deps: tuple[str, ...] = ()
    writer: str | None = None


def _index(dag: list[DagTask]) -> dict[str, DagTask]:
    by_id: dict[str, DagTask] = {}
    for task in dag:
        if task.id in by_id:
            raise ValueError(f"duplicate task id {task.id}")
        by_id[task.id] = task
    for task in dag:
        for dep in task.deps:
            if dep not in by_id:
                raise ValueError(f"task {task.id} depends on unknown task {dep}")
    return by_id


def build_waves(dag: list[DagTask], max_parallel: int | None = None) -> list[list[str]]:
    """Topological waves with shared-writer exclusion inside each wave."""

    by_id = _index(dag)
    done: set[str] = set()
    remaining = set(by_id)
    waves: list[list[str]] = []
    while remaining:
        ready = sorted(tid for tid in remaining if all(dep in done for dep in by_id[tid].deps))
        if not ready:
            raise DagCycleError(f"dependency cycle among {sorted(remaining)}")
        wave: list[str] = []
        writers: set[str] = set()
        for tid in ready:
            if max_parallel is not None and len(wave) >= max_parallel:
                break
            task = by_id[tid]
            if task.writer is not None and task.writer in writers:
                continue
            wave.append(tid)
            if task.writer is not None:
                writers.add(task.writer)
        waves.append(wave)
        done.update(wave)
        remaining.difference_update(wave)
    return waves


def plan(dag: list[DagTask], max_parallel: int | None = None) -> list[list[str]]:
    """Deterministic alias for build_waves (stable for reproducibility)."""

    return build_waves(dag, max_parallel=max_parallel)


@dataclass(frozen=True)
class OrchestratorResult:
    failed_ids: frozenset[str]

    def failed(self, task_id: str) -> bool:
        return task_id in self.failed_ids


class Orchestrator:
    def __init__(self, runner: Callable[[DagTask], None], max_retries: int = 0) -> None:
        self._runner = runner
        self._max_retries = max_retries
        self._cancelled: set[str] = set()

    def cancel(self, task_id: str) -> None:
        self._cancelled.add(task_id)

    def execute(self, dag: list[DagTask]) -> OrchestratorResult:
        by_id = _index(dag)
        failed: set[str] = set()
        for wave in build_waves(dag):
            for tid in wave:
                task = by_id[tid]
                if tid in self._cancelled:
                    failed.add(tid)
                    continue
                if any(dep in failed or dep in self._cancelled for dep in task.deps):
                    failed.add(tid)
                    continue
                succeeded = False
                for _attempt in range(self._max_retries + 1):
                    try:
                        self._runner(task)
                        succeeded = True
                        break
                    except Exception:
                        continue
                if not succeeded:
                    failed.add(tid)
        return OrchestratorResult(frozenset(failed))


__all__ = ["DagCycleError", "DagTask", "Orchestrator", "OrchestratorResult", "build_waves", "plan"]