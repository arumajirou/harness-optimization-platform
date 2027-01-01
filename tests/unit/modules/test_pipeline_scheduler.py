"""AS03 scheduler: DAG release, resource caps, conflicts, overlap, starvation.

Determinism comes from an injectable fake clock; actual overlap is proven by
span timestamps (fake-clock makespan and a real-timer wall-clock test).
"""

import asyncio

import pytest

from optimizer_platform.modules.pipeline.models import (
    ResourceBudget,
    Run,
    Task,
    TaskState,
)
from optimizer_platform.modules.pipeline.scheduler import Scheduler


class FakeClock:
    """Virtual monotonic clock; concurrent sleeps share the wake time."""

    def __init__(self) -> None:
        self.now_s = 0.0

    async def sleep(self, dur: float) -> None:
        wake = self.now_s + dur
        await asyncio.sleep(0)
        self.now_s = max(self.now_s, wake)

    def __call__(self) -> float:
        return self.now_s


def make_run(*tasks: Task, **kw) -> Run:
    return Run(run_id="r", base_sha="s", tasks={t.id: t for t in tasks}, **kw)


async def dur_exec(
    clock: FakeClock, dur: float, log: list | None = None, name: str = ""
):
    async def execute(task: Task):
        if log is not None:
            log.append(("start", task.id, clock()))
        await clock.sleep(dur)
        if log is not None:
            log.append(("end", task.id, clock()))
        return f"{name}{task.id}"

    return execute


def test_independent_tasks_overlap_and_makespan_beats_sequential():
    clock = FakeClock()
    run = make_run(
        Task("a", resource_class="cpu"),
        Task("b", resource_class="cpu"),
        Task("c", deps=("a", "b"), resource_class="cpu"),
        budget=ResourceBudget(cpu=2),
    )

    async def execute(task: Task):
        await clock.sleep(10.0)
        return task.id

    sched = Scheduler(run, execute, clock=clock, sleep=clock.sleep)
    results = asyncio.run(sched.run_all())
    assert results["c"].state is TaskState.SUCCEEDED
    # a and b run in parallel: makespan = 10 + 10, not 30
    assert results["c"].ended <= 20.0
    # sequential control: sum of durations
    sequential_makespan = 30.0
    assert results["c"].ended < sequential_makespan


def test_real_timer_overlap_is_positive():
    """Wall-clock proof: a GPU-style task and an independent CPU task overlap."""
    run = make_run(
        Task("g", resource_class="gpu"),
        Task("c", resource_class="cpu"),
    )
    spans: dict[str, tuple[float, float]] = {}

    async def execute(task: Task):
        t0 = asyncio.get_event_loop().time()
        await asyncio.sleep(0.05)
        spans[task.id] = (t0, asyncio.get_event_loop().time())
        return task.id

    sched = Scheduler(run, execute)
    asyncio.run(sched.run_all())
    g0, g1 = spans["g"]
    c0, c1 = spans["c"]
    overlap = min(g1, c1) - max(g0, c0)
    assert overlap > 0.0, "GPU inference and CPU tool work must actually overlap"


def test_cpu_concurrency_cap():
    clock = FakeClock()
    run = make_run(
        *[Task(f"t{i}", resource_class="cpu") for i in range(6)],
        budget=ResourceBudget(cpu=2),
    )
    active = 0
    peak = 0

    async def execute(task: Task):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await clock.sleep(5.0)
        active -= 1
        return task.id

    sched = Scheduler(run, execute, clock=clock, sleep=clock.sleep)
    asyncio.run(sched.run_all())
    assert peak <= 2


def test_gpu_single_stream():
    clock = FakeClock()
    run = make_run(Task("g1", resource_class="gpu"), Task("g2", resource_class="gpu"))
    active = 0
    peak = 0

    async def execute(task: Task):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await clock.sleep(5.0)
        active -= 1
        return task.id

    sched = Scheduler(run, execute, clock=clock, sleep=clock.sleep)
    asyncio.run(sched.run_all())
    assert peak == 1


def test_writer_exclusivity():
    clock = FakeClock()
    run = make_run(
        Task("w1", resource_class="writer", writes=("f",)),
        Task("w2", resource_class="writer", writes=("g",)),
    )
    active = 0
    peak = 0

    async def execute(task: Task):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await clock.sleep(5.0)
        active -= 1
        return task.id

    sched = Scheduler(run, execute, clock=clock, sleep=clock.sleep)
    asyncio.run(sched.run_all())
    assert peak == 1


def test_read_write_conflict_is_serialised():
    clock = FakeClock()
    # cpu=2 on purpose: the semaphore must NOT hide a conflict-logic bug
    run = make_run(
        Task("w", resource_class="cpu", writes=("x",)),
        Task("r", resource_class="cpu", reads=("x",)),
        budget=ResourceBudget(cpu=2),
    )
    log: list = []

    async def execute(task: Task):
        log.append(("start", task.id, clock()))
        await clock.sleep(10.0)
        log.append(("end", task.id, clock()))
        return task.id

    sched = Scheduler(run, execute, clock=clock, sleep=clock.sleep)
    asyncio.run(sched.run_all())
    starts = {tid: t for kind, tid, t in log if kind == "start"}
    ends = {tid: t for kind, tid, t in log if kind == "end"}
    # one must finish before the other starts (no overlap)
    assert ends["w"] <= starts["r"] or ends["r"] <= starts["w"]


def test_dependency_starts_only_after_verification():
    clock = FakeClock()
    run = make_run(Task("a"), Task("b", deps=("a",)))
    log: list = []

    async def execute(task: Task):
        log.append(("start", task.id, clock()))
        await clock.sleep(5.0)
        log.append(("end", task.id, clock()))
        return task.id

    sched = Scheduler(run, execute, clock=clock, sleep=clock.sleep)
    asyncio.run(sched.run_all())
    ends = {tid: t for kind, tid, t in log if kind == "end"}
    starts = {tid: t for kind, tid, t in log if kind == "start"}
    assert starts["b"] >= ends["a"]


def test_failed_dependency_blocks_descendants():
    clock = FakeClock()
    run = make_run(Task("a"), Task("b", deps=("a",)), Task("c", deps=("b",)))
    fail_ids = {"a"}

    async def execute(task: Task):
        if task.id in fail_ids:
            raise RuntimeError("boom")
        await clock.sleep(1.0)
        return task.id

    sched = Scheduler(run, execute, clock=clock, sleep=clock.sleep)
    results = asyncio.run(sched.run_all())
    assert results["a"].state is TaskState.FAILED
    assert results["b"].state is TaskState.BLOCKED
    assert results["c"].state is TaskState.BLOCKED


def test_verification_failure_blocks_success():
    clock = FakeClock()
    run = make_run(Task("a"), Task("b", deps=("a",)))

    async def execute(task: Task):
        await clock.sleep(1.0)
        return task.id

    sched = Scheduler(
        run, execute, clock=clock, sleep=clock.sleep, verify=lambda t, r: t.id != "a"
    )
    results = asyncio.run(sched.run_all())
    assert results["a"].state is TaskState.FAILED
    assert results["b"].state is TaskState.BLOCKED


def test_starvation_prevention_bounded_wait_under_saturation():
    clock = FakeClock()
    # cpu=1 saturated by three high-priority tasks; the low-priority waiter
    # must have a bounded wait (aging score grows with wait time).
    run = make_run(
        Task("w", priority=0),
        Task("h1", priority=5),
        Task("h2", priority=5),
        Task("h3", priority=5),
        budget=ResourceBudget(cpu=1),
    )
    starts: dict[str, float] = {}

    async def execute(task: Task):
        starts[task.id] = clock()
        await clock.sleep(1.0)
        return task.id

    sched = Scheduler(run, execute, clock=clock, sleep=clock.sleep, aging_per_s=1.0)
    asyncio.run(sched.run_all())
    # bounded wait: the waiter starts no later than the high-priority total
    assert starts["w"] <= 3.0 + 1e-9
    # aging term exists in selection scoring
    assert sched.score(Task("x", priority=0), ready_at=0.0, now=10.0) > sched.score(
        Task("y", priority=5), ready_at=10.0, now=10.0
    )


def test_backpressure_bounds_concurrent_jobs():
    clock = FakeClock()
    run = make_run(*[Task(f"t{i}") for i in range(20)])
    active = 0
    peak = 0

    async def execute(task: Task):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await clock.sleep(1.0)
        active -= 1
        return task.id

    sched = Scheduler(run, execute, clock=clock, sleep=clock.sleep, max_concurrent=4)
    asyncio.run(sched.run_all())
    assert peak <= 4


def test_cancellation_leaves_no_running_tasks():
    run = make_run(*[Task(f"t{i}") for i in range(4)])
    started: list[str] = []

    async def execute(task: Task):
        started.append(task.id)
        await asyncio.sleep(10.0)
        return task.id

    sched = Scheduler(run, execute)

    async def cancel_after_start():
        task = asyncio.create_task(sched.run_all())
        while len(started) < 1:
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_after_start())
    assert all(
        t.state in (TaskState.CANCELLED, TaskState.PENDING, TaskState.READY)
        for t in run.tasks.values()
    )


def test_duplicate_events_suppressed():
    clock = FakeClock()
    run = make_run(Task("a"))
    events: list = []

    async def execute(task: Task):
        await clock.sleep(1.0)
        return task.id

    sched = Scheduler(
        run, execute, clock=clock, sleep=clock.sleep, on_event=events.append
    )
    asyncio.run(sched.run_all())
    ids = [e["event_id"] for e in events]
    assert len(ids) == len(set(ids))
