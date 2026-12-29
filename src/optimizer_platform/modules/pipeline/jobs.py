"""AS05/P0 runtime integration: external scheduler adapter with a non-blocking
job layer (submit / poll / retrieve / cancel) over the DAG scheduler.

Isolated OpenCode execution is unavailable on this host (documented boundary),
so this module implements the compatible external scheduler + non-blocking job
adapter required by issue #53.

P0 guarantees:
- OpenAI-compatible transport (transport.py) with the verified Basalt request
  shape (model/messages/options/streaming/provider errors), not the old
  prompt-only mock protocol.
- Atomic single-DAG admission: concurrent ``submit_dag`` calls are refused, so
  global GPU exclusivity cannot be bypassed.
- Cancellation/shutdown: the GPU lease stays held until the in-flight HTTP
  request is confirmed terminated; on unconfirmed termination the lease is
  quarantined and further GPU work fails closed.

P1: HYBRID expands to a dependency-aware DAG (tool tasks + final inference);
the proposed budget travels in request options (session-level budget writing
stays with the live thinking-depth plugin — the OpenCode adapter never writes
it); base_sha is the verified runtime revision; terminal events record
``ended_at`` exactly once; submit validates ids/kinds/deps/resource classes;
bounded job retention and deterministic shutdown.
"""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field

from optimizer_platform.modules.reasoning.router import RoutingContext, route
from optimizer_platform.modules.reasoning.tools import ToolAvailability

from .execution import BoundedExecution, ExecutionRefused
from .models import Run, Task
from .transport import ChatCompletionsTransport, ChatMessage, GpuLease, ProviderError

TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED"}
VERIFIED_RUNTIME_SHA = "fa21736434c666be1aef51e87a091dfdb20f0e2b"
VERIFIED_MODEL = "swift-qwen4-35b-a3b-nvfp4-basalt-512k"
JOB_RETENTION = 256
SHUTDOWN_GRACE_S = 5.0
RESOURCE_CLASSES = ("cpu", "gpu", "writer", "none")
JOB_KINDS = ("tool", "inference")


class JobNotReady(Exception):
    """Result requested before the job succeeded."""


class DagAdmissionError(Exception):
    """Concurrent DAG submission refused; GPU exclusivity preserved."""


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
    """Seven-mode router -> single resource/tool spec (budget proposal-only)."""
    return route_to_dag_specs(text, task_id, allowed)[0]


def route_to_dag_specs(
    text: str,
    task_id: str,
    allowed: frozenset[str] | set[str] = frozenset(
        {"python_reason", "shell", "mcp", "memory"}
    ),
) -> list[JobSpec]:
    """HYBRID expands into a dependency-aware DAG: one task per required tool,
    then a final GPU inference task depending on all tool tasks. Other modes
    yield a single spec."""
    availability = ToolAvailability(
        python_reason="python_reason" in allowed,
        shell="shell" in allowed,
        mcp="mcp" in allowed,
        memory="memory" in allowed,
    )
    decision = route(text, RoutingContext(availability=availability))
    mode = decision.mode.value
    budget = decision.budget
    if mode in ("NATIVE_SIMPLE", "NATIVE_DEEP"):
        return [
            JobSpec(
                task_id=task_id,
                kind="inference",
                resource_class="gpu",
                payload={
                    "mode": mode,
                    "prompt": text,
                    "options": {"reasoning_budget_tokens": budget},
                },
            )
        ]
    if mode == "PYTHON":
        return [
            JobSpec(
                task_id=task_id,
                kind="tool",
                resource_class="cpu",
                tool="python_reason",
                payload={
                    "mode": mode,
                    "prompt": text,
                    "options": {"reasoning_budget_tokens": budget},
                },
            )
        ]
    if mode == "SHELL":
        return [
            JobSpec(
                task_id=task_id,
                kind="tool",
                resource_class="cpu",
                tool="shell",
                payload={
                    "mode": mode,
                    "prompt": text,
                    "options": {"reasoning_budget_tokens": budget},
                },
            )
        ]
    if mode == "MCP":
        return [
            JobSpec(
                task_id=task_id,
                kind="tool",
                resource_class="cpu",
                tool="mcp",
                payload={
                    "mode": mode,
                    "prompt": text,
                    "options": {"reasoning_budget_tokens": budget},
                },
            )
        ]
    if mode == "MEMORY":
        return [
            JobSpec(
                task_id=task_id,
                kind="tool",
                resource_class="cpu",
                tool="memory",
                payload={
                    "mode": mode,
                    "prompt": text,
                    "options": {"reasoning_budget_tokens": budget},
                },
            )
        ]
    # HYBRID: every required tool becomes its own task; final inference waits.
    tools = list(decision.required_tools) or ["python_reason"]
    specs: list[JobSpec] = []
    for index, tool in enumerate(tools):
        specs.append(
            JobSpec(
                task_id=f"{task_id}:tool:{index}",
                kind="tool",
                resource_class="cpu",
                tool=tool,
                payload={
                    "mode": mode,
                    "prompt": text,
                    "options": {"reasoning_budget_tokens": budget},
                },
            )
        )
    specs.append(
        JobSpec(
            task_id=f"{task_id}:infer",
            kind="inference",
            resource_class="gpu",
            deps=tuple(spec.task_id for spec in specs),
            payload={
                "mode": mode,
                "prompt": text,
                "options": {"reasoning_budget_tokens": budget},
            },
        )
    )
    return specs


class RuntimeAdapter:
    """Non-blocking job API backed by a dedicated event-loop thread.

    Scope limitation (independent review): ``cancel`` cancels the whole
    wrapper task (DAG-wide, not per-job) and admission is single-DAG
    (concurrent submits are refused, P0-2). The GPU lease keeps inference
    exclusive across cancellation until termination is confirmed (P0-3).
    """

    def __init__(
        self,
        allowed_tools: set[str] | frozenset[str],
        inference_url: str | None = None,
        model: str = VERIFIED_MODEL,
        stream: bool = False,
        timeout_s: float = 30.0,
    ):
        self.allowed = frozenset(allowed_tools)
        self.inference_url = inference_url
        self._bounded = BoundedExecution(allowed_tools=self.allowed)
        self._jobs: dict[str, Job] = {}
        self._order: list[str] = []
        self._lock = threading.Lock()
        self._admission = threading.Lock()
        self._admitted = False
        self._closed = False
        self._current: Future | None = None
        self._holder: list[asyncio.Task] = []
        self._lease = GpuLease()
        self._infer_pool = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="gpu-infer"
        )
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._loop.run_forever, daemon=True, name="runtime-adapter"
        )
        self._thread.start()
        self._transport = (
            ChatCompletionsTransport(
                inference_url, model, timeout_s=timeout_s, stream=stream
            )
            if inference_url
            else None
        )

    # ------------------------------------------------------------- job api
    def submit_dag(self, specs: list[JobSpec]) -> dict[str, str]:
        """Validate synchronously, admit atomically (single DAG), start
        without blocking. Returns task_id -> job_id immediately."""
        if self._closed:
            raise RuntimeError("adapter is shut down")
        self._validate(specs)
        with self._admission:
            if self._admitted:
                raise DagAdmissionError(
                    "concurrent DAG submission refused; single-DAG admission keeps GPU exclusivity"
                )
            self._admitted = True
        for spec in specs:
            if spec.kind == "tool" and spec.tool not in self.allowed:
                self._release_admission()
                raise ExecutionRefused(
                    f"tool {spec.tool!r} is not in the allowed set; submission refused"
                )
            if spec.kind == "inference" and self._transport is None:
                self._release_admission()
                raise ExecutionRefused(
                    "no inference endpoint configured; submission refused"
                )
        job_ids = {spec.task_id: uuid.uuid4().hex for spec in specs}
        with self._lock:
            self._prune_retention()
            for spec in specs:
                job = Job(id=job_ids[spec.task_id], task_id=spec.task_id)
                self._jobs[job.id] = job
                self._order.append(job.id)

        async def wrapper() -> None:
            current = asyncio.current_task()
            if current is not None:
                self._holder.append(current)
            try:
                await self._run(specs, job_ids)
            finally:
                self._holder.clear()
                self._release_admission()

        self._current = asyncio.run_coroutine_threadsafe(wrapper(), self._loop)
        return dict(job_ids)

    def _validate(self, specs: list[JobSpec]) -> None:
        seen: set[str] = set()
        ids = {spec.task_id for spec in specs}
        for spec in specs:
            if spec.task_id in seen:
                raise ValueError(f"duplicate task id in submission: {spec.task_id}")
            seen.add(spec.task_id)
            if spec.kind not in JOB_KINDS:
                raise ValueError(
                    f"invalid job kind {spec.kind!r} for task {spec.task_id}"
                )
            if spec.resource_class not in RESOURCE_CLASSES:
                raise ValueError(
                    f"invalid resource_class {spec.resource_class!r} for task {spec.task_id}"
                )
            for dep in spec.deps:
                if dep not in ids:
                    raise ValueError(
                        f"task {spec.task_id} depends on missing task {dep}"
                    )
            if spec.kind == "tool" and (spec.tool is None or spec.fn is None):
                raise ValueError(f"tool task {spec.task_id} requires tool and fn")

    def _release_admission(self) -> None:
        with self._admission:
            self._admitted = False

    def _prune_retention(self) -> None:
        while len(self._order) > JOB_RETENTION:
            for job_id in list(self._order):
                job = self._jobs.get(job_id)
                if job is not None and job.state in TERMINAL:
                    del self._jobs[job_id]
                    self._order.remove(job_id)
                    break
            else:
                break  # nothing terminal to evict; keep bounded by live jobs

    def poll(self, job_id: str) -> str:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        return job.state

    def job_snapshot(self, job_id: str) -> tuple[str, object, str | None]:
        """(state, result, error) for external services; KeyError if unknown."""
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        return job.state, job.result, job.error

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
            deadline = time.monotonic() + SHUTDOWN_GRACE_S
            while time.monotonic() < deadline and not future.done():
                time.sleep(0.01)
        # GPU lease: wait until the in-flight request confirmed termination;
        # otherwise quarantine (fail closed) — P0-3.
        if not self._lease.wait_until_free(SHUTDOWN_GRACE_S):
            self._lease.quarantine(
                "shutdown: in-flight inference termination unconfirmed"
            )
        self._closed = True
        self._infer_pool.shutdown(wait=True)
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
                "retry_wait": "RETRY_WAIT",
            }.get(name, "QUEUED")
            with self._lock:
                job = self._jobs[job_id]
                job.state = state
                if name == "started" and job.started_at is None:
                    job.started_at = time.monotonic()
                if name in ("completed", "failed", "blocked", "cancelled"):
                    if job.ended_at is None:
                        job.ended_at = time.monotonic()
                    if name in ("failed", "blocked"):
                        job.error = f"event:{name}"

        async def execute(task: Task) -> object:
            spec = by_id[task.id]
            if spec.kind == "inference":
                value: object = await self._infer(spec.payload, task.id)
            elif spec.tool is not None and spec.fn is not None:
                value = await self._bounded.execute(spec.tool, spec.payload, spec.fn)
            else:
                raise ExecutionRefused(f"spec {task.id} has no tool/fn")
            with self._lock:
                self._jobs[job_ids[task.id]].result = value
            return value

        run = Run(
            run_id=f"runtime-{uuid.uuid4().hex[:8]}",
            base_sha=VERIFIED_RUNTIME_SHA,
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

    async def _infer(self, payload: dict, job_id: str | None = None) -> str:
        transport = self._transport
        if transport is None:
            raise ExecutionRefused("no inference endpoint configured")
        if self._lease.quarantined:
            raise ProviderError(
                "GPU lease quarantined: previous request termination unconfirmed"
            )
        prompt = payload.get("prompt")
        if not isinstance(prompt, str) or not prompt:
            raise ProviderError("inference payload missing prompt")
        options = payload.get("options") or None
        messages = [ChatMessage(role="user", content=prompt)]

        def guarded() -> str:
            # The lease is held until the HTTP call returns: cancellation of
            # the asyncio side cannot terminate it (P0-3).
            if not self._lease.acquire(timeout_s=60.0):
                raise ProviderError("GPU lease unavailable (quarantined or held)")
            try:
                return transport.complete(messages, options=options, job_id=job_id)
            finally:
                self._lease.release()

        future = asyncio.get_running_loop().run_in_executor(self._infer_pool, guarded)
        return await asyncio.wrap_future(future)


def adapter_from_config(
    allowed: set[str], base_url: str, model: str = VERIFIED_MODEL
) -> RuntimeAdapter:
    """Convenience factory for the reproducible CLI/plugin path."""
    return RuntimeAdapter(allowed_tools=allowed, inference_url=base_url, model=model)
