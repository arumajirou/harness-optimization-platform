"""Dependency-aware scheduler for adaptive execution (mission §4C).

Guarantees:
- a task starts only after every ``depends_on`` task SUCCEEDED
- live concurrency never exceeds ``SchedulerPolicy.max_concurrency``
  (hard ceiling 8 for CPU work)
- tasks flagged ``writer`` never run concurrently with another writer
- failures isolate: dependents become ``SKIPPED``, independent branches run
- ``FailureClass.SAFETY`` outcomes stop the entire schedule (no further
  task is started)
- retries are bounded and backoff-controlled
- cancellation signals running tasks and cancels everything queued
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

MAX_CPU_CONCURRENCY = 8
Runner = Callable[["ScheduleTask", threading.Event], Mapping[str, Any]]


class FailureClass(Enum):
    TRANSIENT = "transient"
    SAFETY = "safety"


@dataclass(frozen=True)
class ScheduleTask:
    id: str
    command: Sequence[str] | str
    depends_on: tuple[str, ...] = ()
    writer: bool = False
    timeout_seconds: float | None = None
    max_retries: int | None = None


@dataclass(frozen=True)
class SchedulerPolicy:
    max_concurrency: int = 4
    max_retries: int = 0
    retry_backoff_seconds: float = 0.0

    def __post_init__(self) -> None:
        if not 1 <= self.max_concurrency <= MAX_CPU_CONCURRENCY:
            raise ValueError(
                f"max_concurrency must be within 1..{MAX_CPU_CONCURRENCY}"
            )
        if self.max_retries < 0:
            raise ValueError("max_retries must be >= 0")
        if self.retry_backoff_seconds < 0:
            raise ValueError("retry_backoff_seconds must be >= 0")


@dataclass
class ScheduleReport:
    statuses: dict[str, str] = field(default_factory=dict)
    order: list[str] = field(default_factory=list)
    outcomes: dict[str, Mapping[str, Any]] = field(default_factory=dict)
    cancelled: bool = False

    @property
    def all_succeeded(self) -> bool:
        return bool(self.statuses) and all(
            status == "SUCCEEDED" for status in self.statuses.values()
        )


def _validate_graph(tasks: Sequence[ScheduleTask]) -> None:
    ids = {task.id for task in tasks}
    if len(ids) != len(tasks):
        raise ValueError("duplicate task ids")
    unknown = {d for task in tasks for d in task.depends_on if d not in ids}
    if unknown:
        raise ValueError(f"unknown dependencies: {sorted(unknown)}")
    resolved: set[str] = set()
    remaining = list(tasks)
    while remaining:
        ready = [t for t in remaining if all(d in resolved for d in t.depends_on)]
        if not ready:
            raise ValueError("step dependency cycle detected")
        for task in ready:
            resolved.add(task.id)
            remaining.remove(task)


def _classify(outcome: Mapping[str, Any]) -> FailureClass:
    declared = outcome.get("failure_class")
    if isinstance(declared, FailureClass):
        return declared
    if declared in (FailureClass.SAFETY.value, "safety"):
        return FailureClass.SAFETY
    return FailureClass.TRANSIENT


def _is_success(outcome: Mapping[str, Any]) -> bool:
    return (
        not outcome.get("timed_out")
        and outcome.get("returncode") == 0
        and not outcome.get("cancelled")
    )


class Scheduler:
    def __init__(self, policy: SchedulerPolicy | None = None) -> None:
        self.policy = policy or SchedulerPolicy()
        self._writer_lock = threading.Lock()
        self._state_lock = threading.Lock()

    def run(
        self,
        tasks: Sequence[ScheduleTask],
        runner: Runner,
        *,
        cancel_after_seconds: float | None = None,
    ) -> ScheduleReport:
        if not tasks:
            return ScheduleReport()
        _validate_graph(tasks)
        report = ScheduleReport()
        cancel = threading.Event()
        statuses: dict[str, str] = {}
        outcomes: dict[str, Mapping[str, Any]] = {}
        completed_ok: set[str] = set()
        safety_stopped = False
        started_at = time.monotonic()

        def attempt_loop(task: ScheduleTask) -> tuple[str, Mapping[str, Any]]:
            retries = (
                self.policy.max_retries if task.max_retries is None else task.max_retries
            )
            attempt = 0
            while True:
                attempt += 1
                with self._state_lock:
                    report.order.append(f"start:{task.id}")
                outcome = dict(runner(task, cancel))
                if _is_success(outcome):
                    return "SUCCEEDED", outcome
                if _classify(outcome) is FailureClass.SAFETY:
                    return "SAFETY_STOPPED", outcome
                if attempt > retries or cancel.is_set():
                    if cancel.is_set() and outcome.get("cancelled"):
                        return "CANCELLED", outcome
                    status = "TIMED_OUT" if outcome.get("timed_out") else "FAILED"
                    return status, outcome
                if self.policy.retry_backoff_seconds:
                    time.sleep(self.policy.retry_backoff_seconds)

        def execute_task(task: ScheduleTask) -> tuple[str, Mapping[str, Any]]:
            if task.writer:
                with self._writer_lock:
                    return attempt_loop(task)
            return attempt_loop(task)

        def harvest(future: Any, task: ScheduleTask) -> None:
            status, outcome = future.result()
            with self._state_lock:
                statuses[task.id] = status
                outcomes[task.id] = outcome
                if status == "SUCCEEDED":
                    completed_ok.add(task.id)
                elif status == "SAFETY_STOPPED":
                    nonlocal safety_stopped
                    safety_stopped = True
                    cancel.set()

        pending = list(tasks)
        running: dict[Any, ScheduleTask] = {}
        with ThreadPoolExecutor(max_workers=self.policy.max_concurrency) as pool:
            while True:
                if (
                    cancel_after_seconds is not None
                    and not cancel.is_set()
                    and time.monotonic() - started_at >= cancel_after_seconds
                ):
                    cancel.set()
                # bounded-queue dispatch: never submit past the concurrency
                # bound, and never start new work after cancel/safety stop
                while (
                    not safety_stopped
                    and not cancel.is_set()
                    and len(running) < self.policy.max_concurrency
                ):
                    ready = next(
                        (
                            t
                            for t in pending
                            if all(dep in completed_ok for dep in t.depends_on)
                        ),
                        None,
                    )
                    if ready is None:
                        break
                    pending.remove(ready)
                    running[pool.submit(execute_task, ready)] = ready
                if not running:
                    if cancel.is_set():
                        for task in pending:
                            statuses[task.id] = "CANCELLED"
                    break  # remaining pending are blocked by non-succeeded deps
                wait_timeout = None
                if cancel_after_seconds is not None and not cancel.is_set():
                    wait_timeout = max(
                        0.0, cancel_after_seconds - (time.monotonic() - started_at)
                    )
                done, _ = wait(
                    set(running),
                    timeout=wait_timeout,
                    return_when=FIRST_COMPLETED,
                )
                for future in done:
                    harvest(future, running.pop(future))
                if not done and wait_timeout is not None:
                    continue  # timer elapsed; re-evaluate cancellation above
                if cancel.is_set():
                    for task in pending:
                        statuses[task.id] = "CANCELLED"
                    pending.clear()
                    while running:
                        done, _ = wait(set(running), return_when=FIRST_COMPLETED)
                        for future in done:
                            task = running.pop(future)
                            status, outcome = future.result()
                            with self._state_lock:
                                statuses[task.id] = status
                                outcomes[task.id] = outcome
                    break
        for task in tasks:
            if task.id not in statuses:
                statuses[task.id] = "SKIPPED"
        report.statuses = statuses
        report.outcomes = outcomes
        report.cancelled = cancel.is_set() and not all(
            status == "SUCCEEDED" for status in statuses.values()
        )
        return report