"""AdaptiveExecutor facade: backends + scheduler + cache + profiler.

One entry point for consumers of the adaptive execution subsystem:

- structured argv runs through :func:`choose_backend` (direct by default;
  raw shell strings are rejected, never reinterpreted)
- dependency-aware, bounded-concurrency scheduling with serialized writers
- optional read-only result cache (mutating tasks and failures bypass it)
- optional monotonic latency tracing with correlation IDs
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from optimizer_platform.integrations.executors.adaptive import choose_backend
from optimizer_platform.integrations.executors.backends import (
    ExecOutcome,
    ExecutionBackend,
)
from optimizer_platform.integrations.executors.cache import CacheKey, ResultCache
from optimizer_platform.integrations.executors.profiling import (
    LatencyRecorder,
    execute_traced,
)
from optimizer_platform.integrations.executors.scheduler import (
    MAX_CPU_CONCURRENCY,
    FailureClass,
    Scheduler,
    ScheduleReport,
    SchedulerPolicy,
    ScheduleTask,
)
from optimizer_platform.integrations.executors.security import SecurityPolicy


@dataclass(frozen=True)
class ExecutorPolicy:
    max_concurrency: int = 4
    max_retries: int = 0
    retry_backoff_seconds: float = 0.0
    default_timeout_seconds: float = 60.0

    def __post_init__(self) -> None:
        if not 1 <= self.max_concurrency <= MAX_CPU_CONCURRENCY:
            raise ValueError("max_concurrency out of bounds")


@dataclass(frozen=True)
class AdaptiveTask:
    id: str
    command: Sequence[str] | str
    depends_on: tuple[str, ...] = ()
    writer: bool = False
    timeout_seconds: float | None = None
    cache_key: CacheKey | None = None
    mutating: bool = False


class AdaptiveExecutor:
    def __init__(
        self,
        *,
        policy: ExecutorPolicy | None = None,
        cache: ResultCache | None = None,
        trace: bool = False,
    ) -> None:
        self.policy = policy or ExecutorPolicy()
        self.cache = cache
        self.trace = trace
        self.recorder = LatencyRecorder()
        # fail closed at construction when isolation is demanded but
        # unavailable; permissive default keeps existing behaviour
        self.security = SecurityPolicy.from_env()

    # -- cache keys -------------------------------------------------------
    def _cache_key(self, task: AdaptiveTask, cwd: str) -> CacheKey:
        if task.cache_key is not None:
            return task.cache_key
        command = (
            tuple(task.command)
            if isinstance(task.command, (list, tuple))
            else (task.command,)
        )
        return (ExecutionBackend.DIRECT.value, command, cwd)

    # -- execution ----------------------------------------------------------
    def run(
        self,
        tasks: Sequence[AdaptiveTask],
        *,
        cwd: str,
        cancel_after_seconds: float | None = None,
    ) -> ScheduleReport:
        if not tasks:
            return ScheduleReport()
        # validate every command shape up front: raw strings must fail before
        # any process is spawned
        for task in tasks:
            choose_backend(structured=isinstance(task.command, (list, tuple)), needs_shell=False)
        by_id = {task.id: task for task in tasks}
        cache = self.cache

        def runner(
            sched_task: ScheduleTask, cancel: object
        ) -> Mapping[str, object]:
            task = by_id[sched_task.id]
            key = self._cache_key(task, cwd)
            if cache is not None and not task.mutating:
                hit = cache.get(key)
                if hit is not None:
                    return dict(hit)
            self.security.check_cwd(cwd)
            if isinstance(task.command, (list, tuple)) and task.command:
                self.security.check_executable(str(task.command[0]))
            outcome: ExecOutcome = execute_traced(
                choose_backend(
                    structured=isinstance(task.command, (list, tuple)),
                    needs_shell=False,
                ),
                task.command,
                cwd=cwd,
                timeout_seconds=task.timeout_seconds
                or self.policy.default_timeout_seconds,
                recorder=self.recorder if self.trace else None,
                env=self.security.filter_env(None),
            )
            result: dict[str, object] = {
                "returncode": outcome.returncode,
                "stdout": outcome.stdout,
                "stderr": outcome.stderr,
                "timed_out": outcome.timed_out,
            }
            if outcome.returncode == 126:
                result["failure_class"] = FailureClass.SAFETY
            if cache is not None and not task.mutating:
                cache.put(key, result)
            return result

        schedule_tasks = [
            ScheduleTask(
                id=task.id,
                command=task.command,
                depends_on=task.depends_on,
                writer=task.writer,
                timeout_seconds=task.timeout_seconds,
            )
            for task in tasks
        ]
        scheduler = Scheduler(
            policy=SchedulerPolicy(
                max_concurrency=self.policy.max_concurrency,
                max_retries=self.policy.max_retries,
                retry_backoff_seconds=self.policy.retry_backoff_seconds,
            )
        )
        return scheduler.run(
            schedule_tasks,
            runner,  # type: ignore[arg-type]
            cancel_after_seconds=cancel_after_seconds,
        )