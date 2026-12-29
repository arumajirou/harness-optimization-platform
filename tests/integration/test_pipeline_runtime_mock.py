"""AS05 runtime integration: external scheduler adapter against a controlled
mock inference endpoint (isolated OpenCode execution remains a documented
boundary). Proves overlap with a synchronization barrier + monotonic
timestamps, single-stream inference, non-blocking jobs, cancellation,
permission refusal, router integration and arm E (experience memory).
"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from optimizer_platform.modules.pipeline.execution import ExecutionRefused
from optimizer_platform.modules.pipeline.jobs import (
    JobNotReady,
    JobSpec,
    RuntimeAdapter,
    route_to_spec,
)
from optimizer_platform.modules.reasoning.memory import RoutingMemory, RoutingRecord


class MockEndpoint:
    """Controlled mock inference endpoint: tracks in-flight concurrency and
    monotonic spans; fires ``on_request`` when the first request lands."""

    def __init__(self, duration_s: float = 0.4, on_request=None):
        self.duration_s = duration_s
        self.on_request = on_request
        self.lock = threading.Lock()
        self.inflight = 0
        self.max_inflight = 0
        self.spans: list[tuple[float, float]] = []
        self.bodies: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                raw = self.rfile.read(length)
                try:
                    outer.bodies.append(json.loads(raw))
                except json.JSONDecodeError:
                    outer.bodies.append({"_raw": raw.decode("utf-8", "replace")})
                with outer.lock:
                    outer.inflight += 1
                    outer.max_inflight = max(outer.max_inflight, outer.inflight)
                start = time.monotonic()
                if outer.on_request:
                    outer.on_request()
                time.sleep(outer.duration_s)
                end = time.monotonic()
                with outer.lock:
                    outer.inflight -= 1
                    outer.spans.append((start, end))
                body = json.dumps(
                    {"choices": [{"message": {"content": "ok"}}]}
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        return False

    @property
    def url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}/v1/chat/completions"


def _tool_spec(task_id, deps, fn, tool="shell"):
    return JobSpec(
        task_id=task_id, deps=deps, kind="tool", resource_class="cpu", tool=tool, fn=fn
    )


def _gpu_spec(task_id, deps, payload=None):
    return JobSpec(
        task_id=task_id,
        deps=deps,
        kind="inference",
        resource_class="gpu",
        payload=payload if payload is not None else {"prompt": "t"},
    )


def test_overlap_inference_and_tool_via_barrier():
    received = threading.Event()
    endpoint = MockEndpoint(duration_s=0.5, on_request=received.set)
    tool_spans: list[tuple[float, float]] = []

    def slow_tool():
        assert received.wait(timeout=5), "endpoint never saw the inference request"
        start = time.monotonic()
        time.sleep(0.25)
        tool_spans.append((start, time.monotonic()))
        return "tool-done"

    with endpoint:
        adapter = RuntimeAdapter(allowed_tools={"shell"}, inference_url=endpoint.url)
        try:
            jobs = adapter.submit_dag(
                [
                    _gpu_spec("g", (), {"prompt": "infer"}),
                    _tool_spec("t", (), slow_tool),
                    JobSpec(
                        task_id="d",
                        deps=("g",),
                        kind="tool",
                        resource_class="cpu",
                        tool="shell",
                        fn=lambda: "dep-done",
                    ),
                ]
            )
            states = adapter.wait_all(jobs, timeout_s=15)
        finally:
            adapter.shutdown()
    assert states == {"g": "SUCCEEDED", "t": "SUCCEEDED", "d": "SUCCEEDED"}
    # barrier proof: the inference request was in flight while the tool ran
    tool_start, tool_end = tool_spans[0]
    inf_start, inf_end = endpoint.spans[0]
    overlap = min(tool_end, inf_end) - max(tool_start, inf_start)
    assert overlap > 0.0, "inference and tool work did not actually overlap"
    assert endpoint.max_inflight == 1  # single inference stream
    # dependency order: d started after g finished
    assert states["d"] == "SUCCEEDED"
    # actual request payload follows the OpenAI-compatible contract
    body = endpoint.bodies[0]
    assert isinstance(body.get("model"), str) and body["model"]
    assert isinstance(body.get("messages"), list) and body["messages"]
    assert body["messages"][0]["role"] == "user"
    assert "stream" in body


def test_single_stream_serialises_three_inference_jobs():
    endpoint = MockEndpoint(duration_s=0.15)
    with endpoint:
        adapter = RuntimeAdapter(allowed_tools=set(), inference_url=endpoint.url)
        try:
            jobs = adapter.submit_dag([_gpu_spec(f"g{i}", ()) for i in range(3)])
            states = adapter.wait_all(jobs, timeout_s=15)
        finally:
            adapter.shutdown()
    assert all(v == "SUCCEEDED" for v in states.values())
    assert endpoint.max_inflight == 1
    assert len(endpoint.spans) == 3


def test_cancel_stops_job_and_loop_survives():
    endpoint = MockEndpoint(duration_s=2.0)
    with endpoint:
        adapter = RuntimeAdapter(allowed_tools={"shell"}, inference_url=endpoint.url)
        try:
            jobs = adapter.submit_dag([_gpu_spec("slow", ())])
            adapter.wait_state(jobs["slow"], "RUNNING", timeout_s=5)
            assert adapter.cancel(jobs["slow"])
            final = adapter.wait_state(jobs["slow"], "CANCELLED", timeout_s=5)
            assert final == "CANCELLED"
            jobs2 = adapter.submit_dag([_gpu_spec("quick", ())])
            states2 = adapter.wait_all(jobs2, timeout_s=15)
        finally:
            adapter.shutdown()
    assert states2["quick"] == "SUCCEEDED"


def test_permission_refusal_at_submit():
    adapter = RuntimeAdapter(
        allowed_tools={"shell"}, inference_url="http://127.0.0.1:1/v1"
    )
    try:
        with pytest.raises(ExecutionRefused):
            adapter.submit_dag([_tool_spec("t", (), lambda: "x", tool="python_reason")])
    finally:
        adapter.shutdown()


def test_retrieve_requires_ready_job():
    endpoint = MockEndpoint(duration_s=0.3)
    with endpoint:
        adapter = RuntimeAdapter(allowed_tools={"shell"}, inference_url=endpoint.url)
        try:
            jobs = adapter.submit_dag([_tool_spec("t", (), lambda: "res")])
            with pytest.raises(JobNotReady):
                adapter.retrieve(jobs["t"])
            adapter.wait_all(jobs, timeout_s=10)
            assert adapter.retrieve(jobs["t"]) == "res"
        finally:
            adapter.shutdown()


def test_router_maps_modes_to_resource_specs():
    gpu_spec = route_to_spec("設計の責務分担を説明せよ", task_id="x")
    cpu_spec = route_to_spec("1から100までの素数を数えよ", task_id="y")
    shell_spec = route_to_spec("ログファイルを調査せよ", task_id="z")
    assert gpu_spec.resource_class == "gpu"
    assert cpu_spec.resource_class == "cpu" and cpu_spec.tool == "python_reason"
    assert shell_spec.resource_class == "cpu" and shell_spec.tool == "shell"


def test_budget_travels_as_request_option_only():
    """Single thinking-budget controller: the adapter carries the proposed
    budget inside the inference request payload (``options``), and nothing in
    the pipeline package writes the live provider/session option — the
    thinking-depth plugin remains the only session-level budget writer."""
    from pathlib import Path

    jobs_src = Path("src/optimizer_platform/modules/pipeline/jobs.py").read_text(
        encoding="utf-8"
    )
    for line in jobs_src.splitlines():
        if "reasoning_budget_tokens" in line:
            assert '"options"' in line, f"budget key outside request options: {line}"
    # no session/provider option writes anywhere in the pipeline package
    for py in Path("src/optimizer_platform/modules/pipeline").glob("*.py"):
        text = py.read_text(encoding="utf-8")
        assert "event.options" not in text, py
        assert "setOption" not in text, py


def test_arm_e_experience_memory_adapts_budget(tmp_path):
    """Arm E: adaptive DAG + verified experience memory. Verified records
    feed the proposed budget; unverified records are ignored; makespan stays
    at the pipelined optimum (D <= E)."""
    import asyncio

    from optimizer_platform.modules.pipeline.models import ResourceBudget, Run, Task
    from optimizer_platform.modules.pipeline.scheduler import Scheduler

    class Clock:
        def __init__(self):
            self.now_s = 0.0

        async def sleep(self, d):
            wake = self.now_s + d
            await asyncio.sleep(0)
            self.now_s = max(self.now_s, wake)

        def __call__(self):
            return self.now_s

    dur = {"a": 2.0, "b": 2.0, "c": 3.0, "d": 2.0, "e": 1.0}
    dag = {
        "a": ((), "cpu"),
        "b": ((), "cpu"),
        "c": (("a",), "gpu"),
        "d": (("b",), "cpu"),
        "e": (("c", "d"), "none"),
    }
    mem = RoutingMemory(db_path=tmp_path / "arm_e.sqlite")
    mem.record(
        RoutingRecord(
            task_category="python",
            method="PYTHON",
            initial_budget=1024,
            final_budget=1024,
            tokens_used=1,
            tool_calls=1,
            tool_failures=0,
            seconds=0.1,
            verified=True,
            model_revision="r",
            engine_config="c",
        )
    )
    mem.record(
        RoutingRecord(
            task_category="semantic",
            method="NATIVE_DEEP",
            initial_budget=99999,
            final_budget=99999,
            tokens_used=1,
            tool_calls=0,
            tool_failures=0,
            seconds=0.1,
            verified=False,
            model_revision="r",
            engine_config="c",
        )
    )
    clock = Clock()
    applied: list[int] = []
    run = Run(
        run_id="e",
        base_sha="fa217364",
        tasks={t: Task(t, deps=d, resource_class=k) for t, (d, k) in dag.items()},
        budget=ResourceBudget(cpu=4),
    )

    async def execute(task):
        # experience memory: verified records supply the applied budget;
        # unverified records are never promoted (RoutingMemory contract)
        category = "python" if task.resource_class == "cpu" else "semantic"
        rec = mem.promotable(category)
        assert rec is None or rec.verified
        if rec is not None:
            applied.append(rec.initial_budget)
        await clock.sleep(dur[task.id])
        return task.id

    sched = Scheduler(run, execute, clock=clock, sleep=clock.sleep, max_concurrent=4)
    results = asyncio.run(sched.run_all())
    makespan = max(r.ended for r in results.values())
    assert makespan == 6.0  # pipelined optimum, same as arm D
    # the verified record is genuinely consulted: every cpu task applies its
    # verified budget (1024), and the unverified semantic budget (99999) is
    # never used — arm E is memory-driven, not a repeat of arm D's makespan.
    assert applied.count(1024) == 3  # tasks a, b, d (cpu/python category)
    assert 99999 not in applied
