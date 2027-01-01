"""Basalt read-only telemetry + request/job correlation tests (issue #53).

Verifies: /v1/status parsing (read-only), X-Job-Id correlation header on the
wire, CorrelatedSpan delta math, CLI telemetry annotation. Uses an isolated
mock endpoint (requirement 12: mock before any live GPU benchmark).
"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from optimizer_platform.interfaces.cli import async_pipeline
from optimizer_platform.modules.pipeline.basalt import (
    BasaltStatusError,
    CorrelatedSpan,
    fetch_status,
)
from optimizer_platform.modules.pipeline.transport import (
    ChatCompletionsTransport,
    ChatMessage,
)

STATUS_BODY = {
    "service": "basalt",
    "loaded": True,
    "concurrency": {"serving": 1, "requested": 1, "running": 0, "queued": 0},
    "activity": {"requests": 42, "in_flight": 0},
}


class BasaltMock:
    """Mock Basalt: /v1/status (GET, read-only) + /v1/chat/completions (POST).
    The request counter increments per chat request so CLI deltas are real."""

    def __init__(self):
        self.lock = threading.Lock()
        self.requests = 0
        self.headers_seen: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/v1/status":
                    with outer.lock:
                        body = dict(STATUS_BODY)
                        body["activity"] = {"requests": outer.requests, "in_flight": 0}
                    raw = json.dumps(body).encode()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                self.rfile.read(length)
                outer.headers_seen.append(dict(self.headers))
                with outer.lock:
                    outer.requests += 1
                time.sleep(0.05)
                body = json.dumps(
                    {"choices": [{"message": {"content": "ok"}}]}
                ).encode()
                self.send_response(200)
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
    def base(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}"


def test_fetch_status_parses_readonly_telemetry():
    with BasaltMock() as mock:
        status = fetch_status(mock.base)
    assert status.loaded is True
    assert status.serving_slots == 1
    assert status.concurrency_running == 0
    assert status.concurrency_queued == 0
    assert status.requests_total == 0  # mock counter starts at zero


def test_fetch_status_unavailable_raises_redacted():
    # port 1 is closed: connection refused -> BasaltStatusError
    with pytest.raises(BasaltStatusError):
        fetch_status("http://127.0.0.1:1", timeout_s=1.0)


def test_transport_sends_correlated_job_id_header():
    with BasaltMock() as mock:
        transport = ChatCompletionsTransport(f"{mock.base}/v1/chat/completions", "m")
        transport.complete([ChatMessage(role="user", content="u")], job_id="job-42")
        transport.complete([ChatMessage(role="user", content="u")])
    with_job, without_job = mock.headers_seen
    assert with_job.get("X-Job-Id") == "job-42"
    assert "X-Job-Id" not in without_job


def test_correlated_span_delta():
    span = CorrelatedSpan(
        job_id="j1",
        start=10.0,
        end=10.5,
        basalt_requests_before=42,
        basalt_requests_after=43,
    )
    assert span.duration_s == pytest.approx(0.5)
    assert span.requests_delta == 1
    plain = CorrelatedSpan(job_id="j2", start=0.0, end=1.0)
    assert plain.requests_delta is None


def test_cli_annotates_basalt_telemetry(capsys):
    with BasaltMock() as mock:
        code = async_pipeline.main(["--arm", "d", "--basalt-status-url", mock.base])
    assert code == 0
    out = json.loads(capsys.readouterr().out.strip())
    assert out["arm"] == "d"
    # the CLI arm is a deterministic timing simulation: it issues no HTTP,
    # so the REAL Basalt counter delta is zero (telemetry never fabricates)
    assert out["basalt_requests_delta"] == 0
    assert out["basalt_running_after"] == 0
    assert out["basalt_queued_after"] == 0
    assert "basalt_error" not in out


def test_adapter_inference_is_counted_and_correlated():
    """Requirement 11: real inference through the adapter increments the
    Basalt request counter, and the request carries the correlated job id."""
    from optimizer_platform.modules.pipeline.jobs import JobSpec, RuntimeAdapter

    with BasaltMock() as mock:
        before = fetch_status(mock.base).requests_total
        adapter = RuntimeAdapter(
            allowed_tools=set(),
            inference_url=f"{mock.base}/v1/chat/completions",
        )
        try:
            jobs = adapter.submit_dag(
                [
                    JobSpec(
                        task_id="infer-1",
                        kind="inference",
                        resource_class="gpu",
                        payload={"prompt": "correlated"},
                    )
                ]
            )
            states = adapter.wait_all(jobs, timeout_s=10)
        finally:
            adapter.shutdown()
        assert states == {"infer-1": "SUCCEEDED"}
        after = fetch_status(mock.base).requests_total
        assert after - before == 1  # real counter delta from the mock Basalt
        # correlated request/job id on the wire
        assert mock.headers_seen[0].get("X-Job-Id") == "infer-1"


def test_cli_without_basalt_url_omits_telemetry(capsys):
    code = async_pipeline.main(["--arm", "a"])
    assert code == 0
    out = json.loads(capsys.readouterr().out.strip())
    assert "basalt_requests_delta" not in out
