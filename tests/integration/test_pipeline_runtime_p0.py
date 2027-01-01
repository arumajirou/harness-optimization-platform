"""P0 negative controls for the runtime adapter (issue #53 final round).

Covers: OpenAI-compatible transport contract, atomic single-DAG admission,
GPU lease hold-until-termination + fail-closed quarantine, pre-scheduling
validation, HYBRID dependency-aware DAG, bounded retention and deterministic
shutdown. Every test proves behaviour through real calls/timestamps, never
through configuration flags.
"""

import json
import threading
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from optimizer_platform.modules.pipeline.jobs import (
    JOB_RETENTION,
    DagAdmissionError,
    Job,
    JobSpec,
    RuntimeAdapter,
    route_to_dag_specs,
)
from optimizer_platform.modules.pipeline.transport import (
    ChatCompletionsTransport,
    ChatMessage,
    GpuLease,
    ProviderError,
    validate_payload,
)

HYBRID_TEXT = "1から100までの素数を数えつつ設計の責務分担も説明せよ"
ALL_TOOLS = frozenset({"python_reason", "shell", "mcp", "memory"})


class FixedEndpoint:
    """Mock Chat Completions endpoint with a preset response."""

    def __init__(self, body: bytes, status: int = 200, duration_s: float = 0.0):
        self.body = body
        self.status = status
        self.duration_s = duration_s
        self.bodies: list[dict] = []
        self.spans: list[tuple[float, float]] = []
        self.lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                raw = self.rfile.read(length)
                try:
                    outer.bodies.append(json.loads(raw))
                except json.JSONDecodeError:
                    outer.bodies.append({})
                start = time.monotonic()
                if outer.duration_s:
                    time.sleep(outer.duration_s)
                end = time.monotonic()
                with outer.lock:
                    outer.spans.append((start, end))
                self.send_response(outer.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(outer.body)))
                self.end_headers()
                self.wfile.write(outer.body)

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


def _gpu(task_id, deps=(), payload=None):
    return JobSpec(
        task_id=task_id,
        deps=deps,
        kind="inference",
        resource_class="gpu",
        payload=payload if payload is not None else {"prompt": "t"},
    )


def _tool(task_id, fn, deps=(), tool="shell"):
    return JobSpec(
        task_id=task_id,
        deps=deps,
        kind="tool",
        resource_class="cpu",
        tool=tool,
        fn=fn,
    )


# ---------------------------------------------------------------- transport
def test_transport_validates_payload_before_network():
    msg = ChatMessage(role="user", content="hi")
    validate_payload("m", [msg])  # ok
    with pytest.raises(ValueError):
        validate_payload("", [msg])  # missing model
    with pytest.raises(ValueError):
        validate_payload("m", [])  # missing messages
    with pytest.raises(ValueError):
        validate_payload("m", [ChatMessage(role="tool", content="x")])  # bad role
    transport = ChatCompletionsTransport("http://127.0.0.1:1/v1", "")
    with pytest.raises(ValueError):
        transport.complete([msg])  # refused before any I/O


def test_transport_sends_openai_compatible_payload():
    body = json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode()
    with FixedEndpoint(body) as endpoint:
        transport = ChatCompletionsTransport(endpoint.url, "test-model")
        out = transport.complete(
            [
                ChatMessage(role="system", content="s"),
                ChatMessage(role="user", content="u"),
            ],
            options={"reasoning_budget_tokens": 1024, "temperature": 0.2},
        )
    assert out == "ok"
    sent = endpoint.bodies[0]
    assert sent["model"] == "test-model"
    assert sent["messages"] == [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u"},
    ]
    assert sent["stream"] is False
    assert sent["reasoning_budget_tokens"] == 1024
    assert sent["temperature"] == 0.2


def test_transport_provider_http_error_and_invalid_bodies():
    err_body = json.dumps({"error": {"message": "boom"}}).encode()
    with FixedEndpoint(err_body, status=500) as endpoint:
        transport = ChatCompletionsTransport(endpoint.url, "m")
        with pytest.raises(ProviderError) as excinfo:
            transport.complete([ChatMessage(role="user", content="u")])
        assert excinfo.value.status == 500

    with FixedEndpoint(b"not-json") as endpoint:
        transport = ChatCompletionsTransport(endpoint.url, "m")
        with pytest.raises(ProviderError):
            transport.complete([ChatMessage(role="user", content="u")])

    with FixedEndpoint(b"{}") as endpoint:
        transport = ChatCompletionsTransport(endpoint.url, "m")
        with pytest.raises(ProviderError):
            transport.complete([ChatMessage(role="user", content="u")])


def test_transport_parses_sse_stream():
    sse = (
        b'data: {"choices":[{"delta":{"content":"he"}}]}\n\n'
        b'data: {"choices":[{"delta":{"content":"llo"}}]}\n\n'
        b"data: [DONE]\n\n"
    )
    with FixedEndpoint(sse) as endpoint:
        transport = ChatCompletionsTransport(endpoint.url, "m", stream=True)
        assert transport.complete([ChatMessage(role="user", content="u")]) == "hello"


def test_transport_empty_sse_is_provider_error():
    with FixedEndpoint(b"data: [DONE]\n\n") as endpoint:
        transport = ChatCompletionsTransport(endpoint.url, "m", stream=True)
        with pytest.raises(ProviderError):
            transport.complete([ChatMessage(role="user", content="u")])


# -------------------------------------------------------------------- lease
def test_lease_single_holder_and_quarantine():
    lease = GpuLease()
    assert lease.acquire(0.1)
    assert not lease.acquire(0.05)  # held -> timeout
    lease.release()
    assert lease.acquire(0.1)  # released -> reacquirable
    lease.quarantine("termination unconfirmed")
    assert not lease.acquire(0.1)  # fail closed forever


# ---------------------------------------------------------------- admission
def test_concurrent_dag_submission_refused():
    with FixedEndpoint(
        json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode(),
        duration_s=1.0,
    ) as endpoint:
        adapter = RuntimeAdapter(allowed_tools=set(), inference_url=endpoint.url)
        try:
            jobs = adapter.submit_dag([_gpu("g1")])
            adapter.wait_state(jobs["g1"], "RUNNING", timeout_s=5)
            # second submission while the first DAG is admitted -> refused
            with pytest.raises(DagAdmissionError):
                adapter.submit_dag([_gpu("g2")])
            states = adapter.wait_all(jobs, timeout_s=15)
            assert states == {"g1": "SUCCEEDED"}
            # after the first DAG terminates, submission succeeds again
            jobs2 = adapter.submit_dag([_gpu("g3")])
            states2 = adapter.wait_all(jobs2, timeout_s=15)
            assert states2 == {"g3": "SUCCEEDED"}
            assert endpoint.spans and len(endpoint.bodies) == 2
        finally:
            adapter.shutdown()


def test_cancelled_inference_does_not_overlap_next_gpu_request():
    """Cancellation does not terminate the HTTP request; the GPU lease must
    keep the next inference from starting before the previous one ended."""
    with FixedEndpoint(
        json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode(),
        duration_s=1.0,
    ) as endpoint:
        adapter = RuntimeAdapter(allowed_tools=set(), inference_url=endpoint.url)
        try:
            jobs = adapter.submit_dag([_gpu("slow")])
            adapter.wait_state(jobs["slow"], "RUNNING", timeout_s=5)
            assert adapter.cancel(jobs["slow"])
            adapter.wait_state(jobs["slow"], "CANCELLED", timeout_s=5)
            # immediate resubmission: the stale request is still in flight
            jobs2 = adapter.submit_dag([_gpu("next")])
            states2 = adapter.wait_all(jobs2, timeout_s=15)
            assert states2 == {"next": "SUCCEEDED"}
            assert len(endpoint.spans) == 2
            _first_start, first_end = endpoint.spans[0]
            second_start, _second_end = endpoint.spans[1]
            assert second_start >= first_end - 0.05, (
                "next GPU request overlapped the cancelled in-flight request"
            )
        finally:
            adapter.shutdown()


def test_quarantined_lease_fails_closed():
    body = json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode()
    with FixedEndpoint(body) as endpoint:
        adapter = RuntimeAdapter(allowed_tools=set(), inference_url=endpoint.url)
        try:
            adapter._lease.quarantine("previous request termination unconfirmed")
            jobs = adapter.submit_dag([_gpu("g")])
            states = adapter.wait_all(jobs, timeout_s=15)
            assert states == {"g": "FAILED"}
            assert endpoint.bodies == []  # no request ever left the adapter
        finally:
            adapter.shutdown()


# --------------------------------------------------------------- validation
def test_submit_validates_before_scheduling():
    adapter = RuntimeAdapter(allowed_tools={"shell"}, inference_url=None)
    try:
        with pytest.raises(ValueError, match="duplicate"):
            adapter.submit_dag([_tool("t", lambda: 1), _tool("t", lambda: 2)])
        with pytest.raises(ValueError, match="kind"):
            adapter.submit_dag([JobSpec(task_id="t", kind="bogus")])
        with pytest.raises(ValueError, match="resource_class"):
            adapter.submit_dag(
                [
                    JobSpec(
                        task_id="t",
                        kind="tool",
                        resource_class="quantum",
                        tool="shell",
                        fn=lambda: 1,
                    )
                ]
            )
        with pytest.raises(ValueError, match="missing"):
            adapter.submit_dag([_tool("t", lambda: 1, deps=("nope",))])
        with pytest.raises(ValueError, match="tool and fn"):
            adapter.submit_dag([JobSpec(task_id="t", kind="tool", tool="shell")])
    finally:
        adapter.shutdown()


# ------------------------------------------------------------------- hybrid
def test_hybrid_expands_to_dependency_aware_dag():
    specs = route_to_dag_specs(HYBRID_TEXT, "h", allowed=ALL_TOOLS)
    assert len(specs) >= 2
    infer = [s for s in specs if s.kind == "inference"]
    tools = [s for s in specs if s.kind == "tool"]
    assert len(infer) == 1
    assert tools, "HYBRID must keep every required tool as its own task"
    assert set(infer[0].deps) == {t.task_id for t in tools}
    # budget travels as a request option inside the payload
    assert infer[0].payload["options"]["reasoning_budget_tokens"] > 0


def test_hybrid_dag_orders_tool_before_inference():
    specs = route_to_dag_specs(HYBRID_TEXT, "h", allowed=ALL_TOOLS)
    tool_spans: list[tuple[float, float]] = []

    def recorder():
        start = time.monotonic()
        time.sleep(0.15)
        tool_spans.append((start, time.monotonic()))
        return "tool-done"

    patched = [replace(s, fn=recorder) if s.kind == "tool" else s for s in specs]
    with FixedEndpoint(
        json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode()
    ) as endpoint:
        adapter = RuntimeAdapter(allowed_tools=ALL_TOOLS, inference_url=endpoint.url)
        try:
            jobs = adapter.submit_dag(patched)
            states = adapter.wait_all(jobs, timeout_s=15)
            assert all(v == "SUCCEEDED" for v in states.values())
            assert len(endpoint.spans) == 1  # single final inference
            infer_start = endpoint.spans[0][0]
            for start, end in tool_spans:
                assert infer_start >= end - 0.05, (
                    "inference started before a tool finished"
                )
        finally:
            adapter.shutdown()


# --------------------------------------------- retention / shutdown / ended_at
def test_retention_prunes_to_bound():
    adapter = RuntimeAdapter(allowed_tools=set())
    try:
        with adapter._lock:
            for i in range(JOB_RETENTION + 50):
                jid = f"j{i}"
                adapter._jobs[jid] = Job(id=jid, task_id=f"t{i}", state="SUCCEEDED")
                adapter._order.append(jid)
        adapter._prune_retention()
        assert len(adapter._order) <= JOB_RETENTION
    finally:
        adapter.shutdown()


def test_shutdown_terminates_threads_and_refuses_submit():
    body = json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode()
    with FixedEndpoint(body) as endpoint:
        adapter = RuntimeAdapter(allowed_tools=set(), inference_url=endpoint.url)
        jobs = adapter.submit_dag([_gpu("g")])
        adapter.wait_all(jobs, timeout_s=10)
        adapter.shutdown()
        assert not adapter._thread.is_alive()
        with pytest.raises(RuntimeError):
            adapter.submit_dag([_gpu("g2")])


def test_terminal_events_record_ended_at():
    with FixedEndpoint(b"{}") as endpoint:  # body unused: tool-only DAG
        adapter = RuntimeAdapter(allowed_tools={"shell"}, inference_url=endpoint.url)
        try:
            jobs = adapter.submit_dag([_tool("t", lambda: "res")])
            adapter.wait_all(jobs, timeout_s=10)
            job = adapter._jobs[jobs["t"]]
            assert job.state == "SUCCEEDED"
            assert job.started_at is not None
            assert job.ended_at is not None and job.ended_at >= job.started_at
        finally:
            adapter.shutdown()


def test_transport_null_content_is_provider_error():
    body = json.dumps({"choices": [{"message": {"content": None}}]}).encode()
    with FixedEndpoint(body) as endpoint:
        transport = ChatCompletionsTransport(endpoint.url, "m")
        with pytest.raises(ProviderError):
            transport.complete([ChatMessage(role="user", content="u")])


def test_missing_prompt_fails_without_leaving_the_adapter():
    body = json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode()
    with FixedEndpoint(body) as endpoint:
        adapter = RuntimeAdapter(allowed_tools=set(), inference_url=endpoint.url)
        try:
            jobs = adapter.submit_dag([_gpu("noprompt", payload={})])
            states = adapter.wait_all(jobs, timeout_s=15)
            assert states == {"noprompt": "FAILED"}
            assert endpoint.bodies == []  # no request was ever sent
        finally:
            adapter.shutdown()
