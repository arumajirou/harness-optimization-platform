"""AS03 resource-aware asynchronous DAG scheduler.

Releases dependency-ready tasks, enforces CPU/GPU/writer concurrency caps,
serialises read/write conflicts, prevents starvation with an aging score,
bounds spawned jobs (backpressure) and propagates cancellation. State
advances only through ``models.transition``; dependent tasks are released
only after their dependency reached SUCCEEDED (verified).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from .models import DagError, FailureSignature, Run, Task, TaskState, transition

ExecuteFn = Callable[[Task], Awaitable[object]]
VerifyFn = Callable[[Task, object], bool]


@dataclass
class TaskResult:
    id: str
    state: TaskState
    started: float | None = None
    ended: float | None = None
    result: object = None
    error: str | None = None


class Scheduler:
    def __init__(
        self,
        run: Run,
        execute: ExecuteFn,
        *,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        verify: VerifyFn | None = None,
        on_event: Callable[[dict], None] | None = None,
        max_concurrent: int = 8,
        aging_per_s: float = 0.0,
    ) -> None:
        if not 1 <= max_concurrent <= 8:
            raise ValueError("max_concurrent must be within 1..8")
        self.run = run
        self.execute = execute
        self.clock = clock or time.monotonic
        self.sleep = sleep or asyncio.sleep
        self.verify = verify or (lambda _task, _result: True)
        self.on_event = on_event
        self.max_concurrent = max_concurrent
        self.aging_per_s = aging_per_s
        self.results: dict[str, TaskResult] = {}
        self._semaphores: dict[str, asyncio.Semaphore] = {}
        self._event_ids: set[str] = set()

    # ------------------------------------------------------------- helpers
    def score(self, task: Task, ready_at: float, now: float) -> float:
        """Priority with aging: the longer a task waits, the higher it climbs."""
        return task.priority + self.aging_per_s * max(0.0, now - ready_at)

    def _semaphore(self, kind: str) -> asyncio.Semaphore:
        if kind not in self._semaphores:
            limit = {"cpu": self.run.budget.cpu, "gpu": 1, "writer": 1}[kind]
            self._semaphores[kind] = asyncio.Semaphore(limit)
        return self._semaphores[kind]

    def _emit(self, name: str, task: Task) -> None:
        if self.on_event is None:
            return
        event_id = f"{self.run.run_id}:{task.id}:{name}:{task.attempt}"
        if event_id in self._event_ids:
            return
        self._event_ids.add(event_id)
        self.on_event(
            {"event_id": event_id, "event": name, "task": task.id, "at": self.clock()}
        )

    # ---------------------------------------------------------- main loop
    async def run_all(self) -> dict[str, TaskResult]:
        tasks = self.run.tasks
        pending: set[str] = {
            tid for tid, t in tasks.items() if t.state is TaskState.PENDING
        }
        ready_at: dict[str, float] = {}
        running: dict[str, asyncio.Task] = {}
        active_reads: set[str] = set()
        active_writes: set[str] = set()
        completed = asyncio.Event()
        last_failure: dict[str, tuple[str, int]] = {}

        def conflicts(tid: str) -> bool:
            t = tasks[tid]
            return bool(
                (t.reads & active_writes)
                or (t.writes & active_writes)
                or (t.writes & active_reads)
            )

        def release_ready() -> None:
            now = self.clock()
            for tid in list(pending):
                t = tasks[tid]
                states = [tasks[d].state for d in t.deps]
                if any(
                    s
                    in (
                        TaskState.FAILED,
                        TaskState.CANCELLED,
                        TaskState.BLOCKED,
                        TaskState.QUARANTINED,
                    )
                    for s in states
                ):
                    tasks[tid] = transition(t, TaskState.BLOCKED)
                    self.results[tid] = TaskResult(
                        tid, TaskState.BLOCKED, error="dependency failed"
                    )
                    self._emit("blocked", tasks[tid])
                    pending.discard(tid)
                    continue
                if all(s is TaskState.SUCCEEDED for s in states):
                    tasks[tid] = transition(t, TaskState.READY)  # PENDING or RETRY_WAIT
                    ready_at[tid] = now
                    self._emit("ready", tasks[tid])
                    pending.discard(tid)

        def spawnable() -> list[str]:
            now = self.clock()
            ready = [
                tid
                for tid, t in tasks.items()
                if t.state is TaskState.READY and tid not in running
            ]
            ready = [tid for tid in ready if not conflicts(tid)]
            ready.sort(
                key=lambda tid: self.score(tasks[tid], ready_at.get(tid, now), now),
                reverse=True,
            )
            return ready

        async def worker(tid: str) -> None:
            t = tasks[tid]
            sem = (
                self._semaphore(t.resource_class)
                if t.resource_class in ("cpu", "gpu", "writer")
                else None
            )
            if sem is not None:
                await sem.acquire()
            try:
                tasks[tid] = transition(tasks[tid], TaskState.RUNNING)
                started = self.clock()
                self.results[tid] = TaskResult(tid, TaskState.RUNNING, started=started)
                self._emit("started", tasks[tid])
                try:
                    value = await self.execute(tasks[tid])
                except asyncio.CancelledError:
                    tasks[tid] = transition(tasks[tid], TaskState.CANCELLED)
                    self.results[tid] = TaskResult(
                        tid, TaskState.CANCELLED, started=started, ended=self.clock()
                    )
                    self._emit("cancelled", tasks[tid])
                    raise
                except Exception as exc:  # noqa: BLE001 - recovery bounds below
                    sig = FailureSignature.of(tid, exc, {})
                    same, count = last_failure.get(tid, ("", 0))
                    count = count + 1 if same == sig.key else 1
                    last_failure[tid] = (sig.key, count)
                    if count >= 2 or tasks[tid].attempt + 1 >= tasks[tid].max_attempts:
                        tasks[tid] = transition(tasks[tid], TaskState.FAILED)
                        self.results[tid] = TaskResult(
                            tid,
                            TaskState.FAILED,
                            started=started,
                            ended=self.clock(),
                            error=str(exc),
                        )
                        self._emit("failed", tasks[tid])
                    else:
                        tasks[tid] = transition(
                            tasks[tid],
                            TaskState.RETRY_WAIT,
                            attempt=tasks[tid].attempt + 1,
                        )
                        self.results[tid] = TaskResult(
                            tid,
                            TaskState.RETRY_WAIT,
                            started=started,
                            ended=self.clock(),
                            error=str(exc),
                        )
                        self._emit("retry_wait", tasks[tid])
                        pending.add(tid)
                else:
                    tasks[tid] = transition(tasks[tid], TaskState.VERIFYING)
                    if self.verify(tasks[tid], value):
                        tasks[tid] = transition(tasks[tid], TaskState.SUCCEEDED)
                        self.results[tid] = TaskResult(
                            tid,
                            TaskState.SUCCEEDED,
                            started=started,
                            ended=self.clock(),
                            result=value,
                        )
                        self._emit("completed", tasks[tid])
                    else:
                        tasks[tid] = transition(tasks[tid], TaskState.FAILED)
                        self.results[tid] = TaskResult(
                            tid,
                            TaskState.FAILED,
                            started=started,
                            ended=self.clock(),
                            error="verification failed",
                        )
                        self._emit("failed", tasks[tid])
                last_failure.pop(tid, None)
            finally:
                t = tasks[tid]
                if t.reads:
                    active_reads.difference_update(t.reads)
                if t.writes:
                    active_writes.difference_update(t.writes)
                if tasks[tid].state is TaskState.RETRY_WAIT:
                    ready_at[tid] = self.clock()
                if sem is not None:
                    sem.release()
                completed.set()

        try:
            while True:
                # Fixpoint: transitive BLOCKED/READY propagation may need
                # several passes over `pending` within one iteration.
                while True:
                    before = len(pending)
                    release_ready()
                    if len(pending) == before:
                        break
                for tid in spawnable():
                    if len(running) >= self.max_concurrent:
                        break
                    if conflicts(tid):
                        continue  # re-check against reservations made in this pass
                    # Reserve conflict keys BEFORE starting the worker so tasks
                    # spawned in the same pass serialise against each other.
                    active_reads.update(tasks[tid].reads)
                    active_writes.update(tasks[tid].writes)
                    running[tid] = asyncio.create_task(worker(tid))
                if not running:
                    if pending or any(
                        t.state is TaskState.READY for t in tasks.values()
                    ):
                        raise DagError(
                            "scheduler deadlock: ready tasks exist but none can run"
                        )
                    break
                completed.clear()
                if any(not t.done() for t in running.values()):
                    await completed.wait()
                # else: all workers finished; loop top filters and breaks
                # (no lost wakeup: completion is re-checked via done()).
                running = {tid: t for tid, t in running.items() if not t.done()}
        except asyncio.CancelledError:
            for worker_task in running.values():
                worker_task.cancel()
            await asyncio.gather(*running.values(), return_exceptions=True)
            raise
        missing = [tid for tid in tasks if tid not in self.results]
        if missing:
            raise DagError(
                f"scheduler finished with unfinished tasks: {sorted(missing)}"
            )
        return self.results
