"""RED tests for the dependency-aware execution scheduler (mission §4C).

Contract:
- tasks declare ``depends_on``; a task starts only when all dependencies
  SUCCEEDED
- concurrency is bounded by ``max_concurrency`` (never exceeds it, observed
  via a live counter)
- writer tasks are serialized (concurrency 1 among themselves)
- a failed/timed-out task isolates its failure: dependents are SKIPPED,
  independent branches keep running
- ``SAFETY`` failures (sandbox/permission/secret violations) stop the whole
  schedule globally
- retries are bounded; cancellation stops queued work and running tasks
  observe the cancel event
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from optimizer_platform.integrations.executors.scheduler import (
    FailureClass,
    ScheduleTask,
    Scheduler,
    SchedulerPolicy,
)


def _ok(task: ScheduleTask) -> dict:
    return {"returncode": 0, "stdout": f"{task.id}\n", "stderr": "", "timed_out": False}


class Recorder:
    def __init__(self, results=None, delay: float = 0.0):
        self.results = results or {}
        self.delay = delay
        self.lock = threading.Lock()
        self.active = 0
        self.peak = 0
        self.writer_active = 0
        self.writer_peak = 0
        self.order: list[str] = []
        self.cancel_seen = threading.Event()

    def __call__(self, task: ScheduleTask, cancel: threading.Event) -> dict:
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
            self.order.append(f"start:{task.id}")
            if task.writer:
                self.writer_active += 1
                self.writer_peak = max(self.writer_peak, self.writer_active)
        try:
            if self.delay:
                # observe cancellation while "working"
                deadline = time.monotonic() + self.delay
                while time.monotonic() < deadline:
                    if cancel.is_set():
                        self.cancel_seen.set()
                        return {"returncode": 130, "stdout": "", "stderr": "cancelled", "timed_out": False, "cancelled": True}
                    time.sleep(0.005)
            outcome = self.results.get(task.id, _ok(task))
            return dict(outcome)
        finally:
            with self.lock:
                self.active -= 1
                if task.writer:
                    self.writer_active -= 1


def test_dependency_order_respected():
    rec = Recorder()
    tasks = [
        ScheduleTask(id="c", command=["true"], depends_on=("a", "b")),
        ScheduleTask(id="a", command=["true"], depends_on=("b",)),
        ScheduleTask(id="b", command=["true"]),
    ]
    report = Scheduler(policy=SchedulerPolicy(max_concurrency=8)).run(tasks, rec)
    order = report.order
    assert order.index("start:b") < order.index("start:a") < order.index("start:c")
    assert report.statuses["c"] == "SUCCEEDED"


def test_cycle_detected():
    tasks = [
        ScheduleTask(id="a", command=["true"], depends_on=("b",)),
        ScheduleTask(id="b", command=["true"], depends_on=("a",)),
    ]
    with pytest.raises(ValueError, match="cycle"):
        Scheduler().run(tasks, Recorder())


def test_max_concurrency_bound_observed():
    rec = Recorder(delay=0.02)
    tasks = [ScheduleTask(id=f"t{i}", command=["true"]) for i in range(12)]
    report = Scheduler(policy=SchedulerPolicy(max_concurrency=4)).run(tasks, rec)
    assert rec.peak <= 4
    assert report.statuses and all(s == "SUCCEEDED" for s in report.statuses.values())


def test_cpu_concurrency_never_exceeds_eight():
    rec = Recorder(delay=0.01)
    tasks = [ScheduleTask(id=f"t{i}", command=["true"]) for i in range(20)]
    Scheduler(policy=SchedulerPolicy(max_concurrency=8)).run(tasks, rec)
    assert rec.peak <= 8


def test_writer_tasks_serialized():
    rec = Recorder(delay=0.02)
    tasks = [
        ScheduleTask(id=f"w{i}", command=["true"], writer=True) for i in range(4)
    ] + [ScheduleTask(id=f"r{i}", command=["true"]) for i in range(4)]
    Scheduler(policy=SchedulerPolicy(max_concurrency=8)).run(tasks, rec)
    assert rec.writer_peak == 1


def test_failure_isolates_dependents_only():
    rec = Recorder(results={"a": {"returncode": 1, "stdout": "", "stderr": "boom", "timed_out": False}})
    tasks = [
        ScheduleTask(id="a", command=["false"]),
        ScheduleTask(id="b", command=["true"], depends_on=("a",)),
        ScheduleTask(id="c", command=["true"]),  # independent branch
    ]
    report = Scheduler(policy=SchedulerPolicy(max_concurrency=4)).run(tasks, rec)
    assert report.statuses["a"] == "FAILED"
    assert report.statuses["b"] == "SKIPPED"
    assert report.statuses["c"] == "SUCCEEDED"


def test_safety_failure_stops_globally():
    calls: list[str] = []

    def runner(task, cancel):
        calls.append(task.id)
        if cancel.is_set():
            return {"returncode": 130, "stdout": "", "stderr": "cancelled", "timed_out": False, "cancelled": True}
        if task.id == "bad":
            return {"returncode": 126, "stdout": "", "stderr": "permission denied", "timed_out": False, "failure_class": FailureClass.SAFETY}
        return _ok(task)

    tasks = [
        ScheduleTask(id="bad", command=["true"]),
        ScheduleTask(id="later1", command=["true"]),
        ScheduleTask(id="later2", command=["true"]),
    ]
    # concurrency 1 makes the stop deterministic: "bad" is observed before any
    # later task can start
    report = Scheduler(policy=SchedulerPolicy(max_concurrency=1)).run(tasks, runner)
    assert report.statuses["bad"] == "SAFETY_STOPPED"
    assert report.statuses["later1"] == "CANCELLED"
    assert report.statuses["later2"] == "CANCELLED"
    assert calls == ["bad"]
    assert report.cancelled


def test_bounded_retries():
    attempts: dict[str, int] = {}
    lock = threading.Lock()

    def runner(task, cancel):
        with lock:
            attempts[task.id] = attempts.get(task.id, 0) + 1
            n = attempts[task.id]
        if task.id == "flaky" and n < 3:
            return {"returncode": 1, "stdout": "", "stderr": "transient", "timed_out": False}
        if task.id == "doomed":
            return {"returncode": 1, "stdout": "", "stderr": "transient", "timed_out": False}
        return _ok(task)

    tasks = [ScheduleTask(id="flaky", command=["true"], max_retries=3)]
    report = Scheduler(policy=SchedulerPolicy(max_concurrency=2, retry_backoff_seconds=0.0)).run(tasks, runner)
    assert report.statuses["flaky"] == "SUCCEEDED"
    assert attempts["flaky"] == 3

    attempts.clear()
    report = Scheduler(policy=SchedulerPolicy(max_retries=2, retry_backoff_seconds=0.0)).run(
        [ScheduleTask(id="doomed", command=["true"])], runner
    )
    assert report.statuses["doomed"] == "FAILED"
    assert attempts["doomed"] == 3  # 1 + 2 retries


def test_cancellation_stops_queued_and_signals_running():
    rec = Recorder(delay=0.3)
    tasks = [ScheduleTask(id=f"t{i}", command=["true"]) for i in range(10)]
    scheduler = Scheduler(policy=SchedulerPolicy(max_concurrency=2))
    report = scheduler.run(tasks, rec, cancel_after_seconds=0.05)
    assert report.cancelled
    assert rec.cancel_seen.is_set()
    not_succeeded = [k for k, v in report.statuses.items() if v != "SUCCEEDED"]
    assert len(not_succeeded) >= 5


def test_timeout_isolated_as_failure():
    rec = Recorder(results={"slow": {"returncode": None, "stdout": "", "stderr": "", "timed_out": True}})
    tasks = [
        ScheduleTask(id="slow", command=["true"], timeout_seconds=1),
        ScheduleTask(id="after", command=["true"], depends_on=("slow",)),
    ]
    report = Scheduler(policy=SchedulerPolicy(max_concurrency=2)).run(tasks, rec)
    assert report.statuses["slow"] == "TIMED_OUT"
    assert report.statuses["after"] == "SKIPPED"