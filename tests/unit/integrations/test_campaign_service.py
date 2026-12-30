"""Campaign service control against a fake basalt-shaped server: CPU-only."""

import json
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from optimizer_platform.integrations.benchmarks import campaign_service as cs


class FakeHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/health":
            body = json.dumps({"status": "ok", "max_context": 524288}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path.startswith("/metrics"):
            body = json.dumps(FAKE_METRICS).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        if self.path != "/v1/chat/completions":
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        chunks = [
            {"choices": [{"delta": {"content": "4"}}]},
            {"choices": [{"delta": {"content": "2"}}]},
            {
                "choices": [{"delta": {}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2},
            },
        ]
        for c in chunks:
            self.wfile.write(f"data: {json.dumps(c)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")


FAKE_METRICS = {
    "engine": {
        "model": "fake",
        "max_context": 524288,
        "context": 524288,
        "spec": 8,
        "kv": "int8",
        "commit": "abc123",
        "version": "0.12.0",
    },
    "requests": [
        {
            "time": 100.0,
            "drafts_offered": 10,
            "drafts_accepted": 5,
            "decode_tok_s": 200.0,
            "prompt_tokens": 1000,
            "prompt_ms": 500.0,
            "duration_s": 2.0,
            "finish": "stop",
        },
        {
            "time": 90.0,
            "drafts_offered": 99,
            "drafts_accepted": 99,
            "decode_tok_s": 1.0,
            "prompt_tokens": 1,
            "prompt_ms": 1.0,
            "duration_s": 9.0,
            "finish": "stop",
        },
    ],
}


@pytest.fixture()
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), FakeHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd.server_address[1]
    httpd.shutdown()


def test_measure_chat_tokens_come_from_usage_not_chunks(server):
    sample = cs.measure_chat(
        "127.0.0.1",
        server,
        "fake",
        [{"role": "user", "content": "17+25?"}],
        max_tokens=64,
    )
    assert sample.error is None
    assert sample.final == "42"
    assert sample.finish == "stop"
    assert sample.output_tokens == 2  # usage, not 2 content chunks + finish chunk
    assert sample.prompt_tokens == 10
    assert sample.ttft_s is not None and sample.wall_s >= sample.ttft_s


def test_measure_chat_error_path(server):
    sample = cs.measure_chat(
        "127.0.0.1", server, "fake", [{"role": "user", "content": "x"}], limit_s=1.0
    )
    assert sample.error is None or "4" in sample.final
    dead = cs.measure_chat("127.0.0.1", 1, "fake", [{"role": "user", "content": "x"}])
    assert dead.error is not None


def test_draft_evidence_filters_by_epoch():
    ev = cs.draft_evidence(FAKE_METRICS, after_epoch=95.0)
    assert ev["requests"] == 1
    assert ev["drafts_offered"] == 10 and ev["drafts_accepted"] == 5
    assert ev["draft_acceptance"] == 0.5
    assert ev["decode_tok_s"] == 200.0
    assert ev["prefill_tok_s"] == pytest.approx(2000.0)
    assert cs.draft_evidence(FAKE_METRICS, after_epoch=0.0)["drafts_offered"] == 109


def test_engine_state():
    st = cs.engine_state(FAKE_METRICS)
    assert st == {
        "model": "fake",
        "max_context": 524288,
        "context": 524288,
        "spec": 8,
        "kv": "int8",
        "commit": "abc123",
        "version": "0.12.0",
    }


def test_energy_and_latency():
    assert cs.energy_wh([(0.0, 360.0), (10.0, 360.0)]) == pytest.approx(1.0)
    assert cs.energy_wh([]) == 0.0
    lat = cs.latency_summary([1.0, 2.0, 3.0, 4.0])
    assert lat["p50_s"] == 2.5 and lat["max_s"] == 4.0
    assert cs.latency_summary([])["p95_s"] is None


def test_gpu_busy_fake_probe():
    class R:
        stdout = "1234, 1024\n"

    assert cs.gpu_busy(probe=lambda *a, **k: R()) == [(1234, 1024)]

    class Empty:
        stdout = ""

    assert cs.gpu_busy(probe=lambda *a, **k: Empty()) == []


def test_stop_tree_kills_child():
    proc = subprocess.Popen(["sleep", "300"], start_new_session=True)
    code = cs.stop_tree(proc)
    assert proc.poll() is not None
    assert code is not None


def test_wait_ready_uses_injected_sleeper():
    calls = []

    def sleeper(_):
        calls.append(1)

    assert cs.wait_ready(lambda: False, timeout_s=0, sleeper=sleeper) is False
    seq = iter([False, True])
    assert cs.wait_ready(lambda: next(seq), timeout_s=10, sleeper=sleeper) is True
    assert calls
