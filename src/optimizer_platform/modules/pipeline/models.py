"""AS02 domain models for the async pipeline: Run/Task/Job aggregates,
state-transition contract, DAG validation, resource budgets, failure
signatures. Pure domain logic; no SDK, no I/O, no scheduler.

Invariants (issue #53):
- DAG must be acyclic with no missing dependencies (validated on Run build).
- Terminal states are final: no unauthorised re-execution.
- RETRY_WAIT -> READY only while the attempt budget is not exhausted.
- ResourceBudget: CPU <= 8, GPU == 1 (single inference stream), writer <= 1.
- FailureSignature normalises and redacts secrets before hashing.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field, replace
from enum import Enum

from optimizer_platform.modules.reasoning.memory import _strip


class DagError(Exception):
    """DAG cycle, missing dependency, duplicate id, or illegal transition."""


class TaskState(str, Enum):
    PENDING = "PENDING"
    READY = "READY"
    RUNNING = "RUNNING"
    VERIFYING = "VERIFYING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    RETRY_WAIT = "RETRY_WAIT"
    CANCELLED = "CANCELLED"
    BLOCKED = "BLOCKED"
    QUARANTINED = "QUARANTINED"


TERMINAL = frozenset(
    {
        TaskState.SUCCEEDED,
        TaskState.FAILED,
        TaskState.CANCELLED,
        TaskState.BLOCKED,
        TaskState.QUARANTINED,
    }
)

_TRANSITIONS: dict[TaskState, frozenset[TaskState]] = {
    TaskState.PENDING: frozenset(
        {TaskState.READY, TaskState.CANCELLED, TaskState.BLOCKED}
    ),
    TaskState.READY: frozenset(
        {TaskState.RUNNING, TaskState.CANCELLED, TaskState.BLOCKED}
    ),
    TaskState.RUNNING: frozenset(
        {
            TaskState.VERIFYING,
            TaskState.FAILED,
            TaskState.RETRY_WAIT,
            TaskState.CANCELLED,
        }
    ),
    TaskState.VERIFYING: frozenset(
        {TaskState.SUCCEEDED, TaskState.FAILED, TaskState.RETRY_WAIT}
    ),
    TaskState.RETRY_WAIT: frozenset(
        {TaskState.READY, TaskState.FAILED, TaskState.CANCELLED}
    ),
    TaskState.SUCCEEDED: frozenset(),
    TaskState.FAILED: frozenset(),
    TaskState.CANCELLED: frozenset(),
    TaskState.BLOCKED: frozenset(),
    TaskState.QUARANTINED: frozenset(),
}


@dataclass(frozen=True)
class ResourceBudget:
    cpu: int = 1
    gpu: int = 1
    writer: int = 1

    def __post_init__(self) -> None:
        if not 1 <= self.cpu <= 8:
            raise ValueError(f"cpu workers must be within 1..8, got {self.cpu}")
        if self.gpu != 1:
            raise ValueError("GPU inference is a single stream (gpu must be 1)")
        if self.writer != 1:
            raise ValueError("writer concurrency is fixed at 1")


@dataclass
class Task:
    """A DAG node. Mutable state transitions go through ``transition``."""

    id: str
    deps: tuple[str, ...] = ()
    resource_class: str = "cpu"
    reads: frozenset[str] = frozenset()
    writes: frozenset[str] = frozenset()
    idempotency_key: str = ""
    state: TaskState = TaskState.PENDING
    attempt: int = 0
    max_attempts: int = 5
    priority: int = 0

    def __post_init__(self) -> None:
        if self.resource_class not in ("cpu", "gpu", "writer", "none"):
            raise ValueError(f"unknown resource_class {self.resource_class!r}")
        if not self.idempotency_key:
            self.idempotency_key = self.id
        self.deps = tuple(self.deps)
        self.reads = frozenset(self.reads)
        self.writes = frozenset(self.writes)


@dataclass(frozen=True)
class FailureSignature:
    """Stable, secret-free fingerprint of a tool failure (identical-stop input)."""

    tool: str
    normalized: str
    key: str

    @staticmethod
    def of(tool: str, exc: BaseException, args: dict) -> FailureSignature:
        text = _strip(f"{type(exc).__name__}:{exc}")
        key = hashlib.sha256(
            f"{tool}|{text}|{sorted(args.items())}".encode()
        ).hexdigest()[:16]
        return FailureSignature(tool=tool, normalized=text, key=key)


@dataclass
class Run:
    run_id: str
    base_sha: str
    tasks: dict[str, Task]
    budget: ResourceBudget = field(default_factory=ResourceBudget)
    deadline_s: float | None = None

    def __post_init__(self) -> None:
        validate_dag(self)


def validate_dag(run: Run) -> None:
    """Reject duplicate ids, missing dependencies and cycles."""
    seen: set[str] = set()
    for task in run.tasks.values():
        if task.id in seen:
            raise DagError(f"duplicate task id: {task.id}")
        seen.add(task.id)
    for task in run.tasks.values():
        for dep in task.deps:
            if dep not in run.tasks:
                raise DagError(f"task {task.id} depends on missing task {dep}")
    # Kahn cycle detection (stdlib graphlib.TopologicalSorter raises on cycles).
    from graphlib import TopologicalSorter

    graph = {tid: tuple(t.deps) for tid, t in run.tasks.items()}
    try:
        list(TopologicalSorter(graph).static_order())
    except ValueError as exc:
        raise DagError(f"cycle in task DAG: {exc}") from exc


def transition(
    task: Task,
    to: TaskState,
    attempt: int | None = None,
    max_attempts: int | None = None,
) -> Task:
    """Advance one task along the legal contract; raise DagError otherwise."""
    if task.state in TERMINAL:
        raise DagError(
            f"task {task.id} is terminal ({task.state.value}); re-execution refused"
        )
    if to not in _TRANSITIONS[task.state]:
        raise DagError(
            f"illegal transition {task.state.value} -> {to.value} for task {task.id}"
        )
    if to is TaskState.READY and task.state is TaskState.RETRY_WAIT:
        used = attempt if attempt is not None else task.attempt
        limit = max_attempts if max_attempts is not None else task.max_attempts
        if used >= limit:
            raise DagError(f"task {task.id} retry budget exhausted ({used}/{limit})")
    if attempt is not None and max_attempts is not None:
        return replace(task, state=to, attempt=attempt, max_attempts=max_attempts)
    if attempt is not None:
        return replace(task, state=to, attempt=attempt)
    if max_attempts is not None:
        return replace(task, state=to, max_attempts=max_attempts)
    return replace(task, state=to)
