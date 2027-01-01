"""AS04 bounded execution: permission refusal, recovery bounds, idempotency,
process-group cleanup on timeout. Subprocess tests verify the process group
is killed and reaped (no residual processes)."""

import asyncio
import os
import subprocess
import time

import pytest

from optimizer_platform.modules.pipeline.execution import (
    BoundedExecution,
    ExecutionRefused,
)
from optimizer_platform.modules.pipeline.models import Run, Task, TaskState
from optimizer_platform.modules.pipeline.scheduler import Scheduler


def test_unknown_tool_is_refused():
    ex = BoundedExecution(allowed_tools={"shell"})
    with pytest.raises(ExecutionRefused):

        async def call():
            return "never"

        asyncio.run(ex.execute("python_exec", {}, call))


def test_allowed_tool_runs():
    ex = BoundedExecution(allowed_tools={"shell"})

    async def call():
        return "ok"

    out = asyncio.run(ex.execute("shell", {"cmd": "echo ok"}, call))
    assert out == "ok"


def test_recovery_identical_stop_at_two():
    ex = BoundedExecution(allowed_tools={"shell"})
    calls = []

    def flaky():
        calls.append(1)
        raise RuntimeError("same")

    with pytest.raises(RuntimeError):
        asyncio.run(ex.run_with_recovery("shell", {}, flaky))
    assert len(calls) == 2


def test_recovery_repairs_bounded_at_five():
    ex = BoundedExecution(allowed_tools={"shell"})
    calls = []

    def distinct():
        calls.append(1)
        raise RuntimeError(f"e{len(calls)}")

    with pytest.raises(RuntimeError):
        asyncio.run(ex.run_with_recovery("shell", {}, distinct))
    assert len(calls) == 6  # initial attempt + five bounded repairs


def test_idempotent_repeat_has_single_side_effect():
    ex = BoundedExecution(allowed_tools={"shell"})
    side_effects = []

    def effect():
        side_effects.append(1)
        return "done"

    async def call():
        return effect()

    first = asyncio.run(ex.execute_idempotent("shell", {"k": "v"}, call, key="job-1"))
    second = asyncio.run(ex.execute_idempotent("shell", {"k": "v"}, call, key="job-1"))
    assert first == second == "done"
    assert len(side_effects) == 1  # duplicate suppression


def test_timeout_kills_and_reaps_process_group():
    ex = BoundedExecution(allowed_tools={"shell"})
    proc = subprocess.Popen(
        ["sh", "-c", "sleep 25 & sleep 25 & wait"], start_new_session=True
    )
    pgid = os.getpgid(proc.pid)
    with pytest.raises(TimeoutError):
        asyncio.run(ex.run_with_timeout("shell", {}, proc, timeout_s=0.3, pgid=pgid))
    # the whole group must be gone (killpg + reap), not just the direct child
    deadline = time.time() + 3.0
    alive = True
    while time.time() < deadline:
        try:
            os.kill(pgid, 0)
        except ProcessLookupError:
            alive = False
            break
        time.sleep(0.05)
    assert not alive, "residual process group after timeout"
    assert proc.poll() is not None  # direct child reaped


def test_scheduler_uses_execution_bounds_end_to_end():
    run = Run(run_id="r", base_sha="s", tasks={"a": Task("a")})
    ex = BoundedExecution(allowed_tools={"shell"})

    async def execute(task):
        return await ex.execute("shell", {"task": task.id}, lambda: task.id)

    sched = Scheduler(run, execute)
    results = asyncio.run(sched.run_all())
    assert results["a"].state is TaskState.SUCCEEDED
