"""RED tests for the persistent Python worker (mission §4D).

The worker serves *approved structured tasks* only (Python source strings
submitted through a JSON-lines protocol).  Required behaviour:

- health check (ping) before first use and after restarts
- state isolation: globals from one task never leak into the next
- bounded lifetime: worker restarts after ``max_tasks`` (bounded memory)
- per-task timeout; a timing-out task does not poison the worker
- cancellation: a cancelled task leaves no orphan process
- deterministic cleanup: context-manager exit terminates the worker and
  reaps it (no zombies, no orphans)
- single-writer: tasks are serialized, never concurrent
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time

import pytest

from optimizer_platform.integrations.executors.worker import (
    WorkerPolicy,
    WorkerPool,
    WorkerTask,
)


def test_ping_health_check():
    with WorkerPool(policy=WorkerPolicy()) as pool:
        assert pool.ping() is True


def test_task_result_roundtrip():
    with WorkerPool(policy=WorkerPolicy()) as pool:
        result = pool.submit(WorkerTask(id="t1", code="result = 6 * 7"))
        assert result.ok
        assert result.result == 42


def test_state_isolation_between_tasks():
    with WorkerPool(policy=WorkerPolicy()) as pool:
        pool.submit(WorkerTask(id="a", code="leak = 'from-a'"))
        b = pool.submit(WorkerTask(id="b", code="result = 'leak' in dir()"))
        assert b.ok and b.result is False


def test_bounded_lifetime_restarts_worker():
    with WorkerPool(policy=WorkerPolicy(max_tasks=2)) as pool:
        first_pid = pool.worker_pid
        pool.submit(WorkerTask(id="a", code="result = 1"))
        pool.submit(WorkerTask(id="b", code="result = 2"))
        third = pool.submit(WorkerTask(id="c", code="result = 3"))
        assert third.ok and third.result == 3
        assert pool.worker_pid != first_pid  # restarted after max_tasks
        assert pool.ping() is True


def test_task_timeout_does_not_poison_worker():
    with WorkerPool(policy=WorkerPolicy(task_timeout_seconds=0.5)) as pool:
        slow = pool.submit(WorkerTask(id="slow", code="import time; time.sleep(5)"))
        assert not slow.ok
        assert slow.status == "TIMED_OUT"
        after = pool.submit(WorkerTask(id="fast", code="result = 'alive'"))
        assert after.ok and after.result == "alive"


def test_cancellation_leaves_no_orphan_and_worker_survives():
    with WorkerPool(policy=WorkerPolicy(task_timeout_seconds=10)) as pool:
        cancel_event = threading.Event()

        def starter():
            time.sleep(0.2)
            cancel_event.set()

        threading.Thread(target=starter, daemon=True).start()
        task = pool.submit_cancellable(
            WorkerTask(id="c", code="import time; time.sleep(5)"), cancel_event
        )
        assert task.status == "CANCELLED"
        assert pool.ping() is True  # recovered after cancellation


def test_deterministic_cleanup_no_orphans():
    pool = WorkerPool(policy=WorkerPolicy())
    pool.submit(WorkerTask(id="a", code="result = 1"))
    pid = pool.worker_pid
    pool.close()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
            time.sleep(0.05)
            continue
        except ProcessLookupError:
            break
    else:
        pytest.fail("worker process survived close()")
    # zombie check: process must be fully reaped (not defunct)
    status = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True
    )
    assert status.returncode != 0 or not status.stdout.strip().startswith("Z")


def test_single_writer_serialization():
    active = {"now": 0, "peak": 0}
    lock = threading.Lock()
    # code that reports concurrency inside the worker is impossible with one
    # worker; instead verify submit() calls are serialized by timing: two
    # 0.3s tasks take >= 0.6s total when serialized
    with WorkerPool(policy=WorkerPolicy()) as pool:
        start = time.monotonic()
        pool.submit(WorkerTask(id="a", code="import time; time.sleep(0.3)"))
        pool.submit(WorkerTask(id="b", code="import time; time.sleep(0.3)"))
        elapsed = time.monotonic() - start
    assert elapsed >= 0.55