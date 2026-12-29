"""AS05 runtime integration: external scheduler adapter with a non-blocking
job layer (submit / poll / retrieve / cancel) over the DAG scheduler.

Isolated OpenCode execution is unavailable on this host (documented boundary:
plugin discovery needs a project opencode.jsonc, config-dir env isolation does
not work, HOME isolation collides with the live managed service). This module
therefore implements the compatible external scheduler + non-blocking job
adapter required by issue #53: single-stream inference through one executor,
parallel tool execution through BoundedExecution, dependency ordering,
permission enforcement and single-writer behaviour preserved by the existing
scheduler. The seven-mode router maps task text to resource/tool specs; the
router budget is proposal-only metadata — the live thinking-depth plugin stays
the single effective budget writer (this module never writes the provider
option).
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
import urllib.request
import uuid
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass, field

from optimizer_platform.modules.reasoning.router import RoutingContext, route

from .execution import BoundedExecution, ExecutionRefused
from .models import Run, Task

TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED"}


class JobNotReady(Exception):
    """Result requested before the job succeeded."""


@dataclass
class JobSpec:
    task_id: str
    deps: tuple[str, ...] = ()
    kind: str = "tool"  # "tool" | "inference"
    resource_class: str = "cpu"
    tool: str | None = None
    fn: Callable[[], object] | None = None
    payload: dict = field(default_factory=dict)


@dataclass
class Job:
    id: str
    task_id: str
    state: str = "QUEUED"
    result: object = None
    error: str | None = None
    submitted_at: float = field(default_factory=time.monotonic)
    started_at: float | None = None
    ended_at: float | None = None


def route_to_spec(
    text: str,
    task_id: str,
    allowed: frozenset[str] | set[str] = frozenset(
        {"python_reason", "shell", "mcp", "memory"}
    ),
) -> JobSpec:
    """Seven-mode router -> resource/tool spec (budget stays proposal-only).
    Availability comes from the allowed set: the router degrades unavailable
    tool modes to NATIVE_DEEP by design."""
    from optimizer_platform.modules.reasoning.tools import ToolAvailability

    availability = ToolAvailability(
        python_reason="python_reason" in allowed,
        shell="shell" in allowed,
        mcp="mcp" in allowed,
        memory="memory" in allowed,
    )
    decision = route(text, RoutingContext(availability=availability))
    mode = decision.mode.value
    if mode in ("NATIVE_SIMPLE", "NATIVE_DEEP"):
        spec = JobSpec(
            task_id=task_id,
            kind="inference",
            resource_class="gpu",
            payload={"mode": mode},
        )
    elif mode == "PYTHON":
        spec = JobSpec(
            task_id=task_id,
            kind="tool",
            resource_class="cpu",
            tool="python_reason",
            payload={"mode": mode},
        )
    elif mode == "SHELL":
        spec = JobSpec(
            task_id=task_id,
            kind="tool",
            resource_class="cpu",
            tool="shell",
            payload={"mode": mode},
        )
    elif mode == "MCP":
        spec = JobSpec(
            task_id=task_id,
            kind="tool",
            resource_class="cpu",
            tool="mcp",
            payload={"mode": mode},
        )
    elif mode == "MEMORY":
        spec = JobSpec(
            task_id=task_id,
            kind="tool",
            resource_class="cpu",
            tool="memory",
            payload={"mode": mode},
        )
    else:  # HYBRID: numeric side first, native side needs no tool
        tools = decision.required_tools
        tool = tools[0] if tools else None
        spec = JobSpec(
            task_id=task_id,
            kind="tool",
            resource_class="cpu",
            tool=tool,
            payload={"mode": mode},
        )
    spec.payload["proposed_budget"] = decision.budget
    return spec


class RuntimeAdapter:
    """Non-blocking job API backed by a dedicated event-loop thread.

    Scope limitation (independent review): ``cancel`` cancels the whole
    wrapper task (DAG-wide, not per-job) and only one DAG is in flight at a
    time (``_current`` single slot). Extend before multi-DAG / per-job needs.
    """

    def __init__(
        self, allowed_tools: set[str] | frozenset[str], inference_url: str | None = None
    ):
        self.allowed = frozenset(allowed_tools)
        self.inference_url = inference_url
        self._bounded = BoundedExecution(allowed_tools=self.allowed)
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._current: Future | None = None
        self._holder: list[asyncio.Task] = []
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._loop.run_forever, daemon=True, name="runtime-adapter"
        )
        self._thread.start()

    # ------------------------------------------------------------- job api
    def submit_dag(self, specs: list[JobSpec]) -> dict[str, str]:
        """Validate permissions synchronously, then start the DAG without
        blocking the caller. Returns task_id -> job_id immediately."""
        for spec in specs:
            if spec.kind == "tool" and spec.tool not in self.allowed:
                raise ExecutionRefused(
                    f"tool {spec.tool!r} is not in the allowed set; submission refused"
                )
            if spec.kind == "inference" and not self.inference_url:
                raise ExecutionRefused(
                    "no inference endpoint configured; submission refused"
                )
        job_ids = {spec.task_id: uuid.uuid4().hex for spec in specs}
        with self._lock:
            for spec in specs:
                self._jobs[job_ids[spec.task_id]] = Job(
                    id=job_ids[spec.task_id], task_id=spec.task_id
                )

        async def wrapper() -> None:
            current = asyncio.current_task()
            if current is not None:
                self._holder.append(current)
            try:
                await self._run(specs, job_ids)
            finally:
                self._holder.clear()

        self._current = asyncio.run_coroutine_threadsafe(wrapper(), self._loop)
        return dict(job_ids)

    def poll(self, job_id: str) -> str:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        return job.state

    def retrieve(self, job_id: str) -> object:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        if job.state != "SUCCEEDED":
            raise JobNotReady(f"job {job_id} is {job.state}, not SUCCEEDED")
        return job.result

    def cancel(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.state in TERMINAL:
                return False
        future = self._current
        if future is None:
            return False
        if self._holder:
            self._loop.call_soon_threadsafe(self._holder[0].cancel)
        else:
            future.cancel()
        return True

    def wait_state(self, job_id: str, state: str, timeout_s: float = 10.0) -> str:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.poll(job_id) == state:
                return state
            time.sleep(0.01)
        raise TimeoutError(f"job {job_id} did not reach {state} within {timeout_s}s")

    def wait_all(self, jobs: dict[str, str], timeout_s: float = 30.0) -> dict[str, str]:
        deadline = time.monotonic() + timeout_s
        task_states: dict[str, str] = {}
        while time.monotonic() < deadline:
            with self._lock:
                task_states = {
                    task_id: self._jobs[job_id].state
                    for task_id, job_id in jobs.items()
                }
            if all(state in TERMINAL for state in task_states.values()):
                return task_states
            time.sleep(0.01)
        raise TimeoutError(f"jobs not terminal within {timeout_s}s: {task_states}")

    def shutdown(self) -> None:
        future = self._current
        if future is not None:
            if self._holder:
                self._loop.call_soon_threadsafe(self._holder[0].cancel)
            else:
                future.cancel()
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and not future.done():
                time.sleep(0.01)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)

    # ---------------------------------------------------------- loop side
    async def _run(self, specs: list[JobSpec], job_ids: dict[str, str]) -> None:
        from .scheduler import Scheduler

        by_id = {spec.task_id: spec for spec in specs}

        def on_event(event: dict) -> None:
            task_id = event["task"]
            job_id = job_ids[task_id]
            name = event["event"]
            state = {
                "ready": "QUEUED",
                "started": "RUNNING",
                "completed": "SUCCEEDED",
                "failed": "FAILED",
                "blocked": "FAILED",
                "cancelled": "CANCELLED",
                "retry_wait": "RUNNING",
            }.get(name, "QUEUED")
            with self._lock:
                job = self._jobs[job_id]
                job.state = state
                if name == "started":
                    job.started_at = time.monotonic()
                if name in TERMINAL or name == "blocked":
                    job.ended_at = time.monotonic()
                    if name in ("failed", "blocked"):
                        job.error = f"event:{name}"

        async def execute(task: Task) -> object:
            spec = by_id[task.id]
            if spec.kind == "inference":
                value: object = await self._infer(spec.payload)
            elif spec.tool is not None and spec.fn is not None:
                value = await self._bounded.execute(spec.tool, spec.payload, spec.fn)
            else:
                raise ExecutionRefused(f"spec {task.id} has no tool/fn")
            with self._lock:
                self._jobs[job_ids[task.id]].result = value
            return value

        run = Run(
            run_id=f"runtime-{uuid.uuid4().hex[:8]}",
            base_sha="cd4f392",
            tasks={
                spec.task_id: Task(
                    spec.task_id, deps=spec.deps, resource_class=spec.resource_class
                )
                for spec in specs
            },
        )
        scheduler = Scheduler(run, execute, on_event=on_event)
        try:
            await scheduler.run_all()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - surface as job failures
            with self._lock:
                for task_id in by_id:
                    job = self._jobs[job_ids[task_id]]
                    if job.state not in TERMINAL:
                        job.state = "FAILED"
                        job.error = str(exc)

    async def _infer(self, payload: dict) -> str:
        url = self.inference_url
        if url is None:
            raise ExecutionRefused("no inference endpoint configured")

        def post() -> str:
            request = urllib.request.Request(
                url,
                data=json.dumps({"prompt": payload.get("prompt", "")}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=30) as response:
                body = json.loads(response.read())
            return body["choices"][0]["message"]["content"]

        return await asyncio.to_thread(post)
