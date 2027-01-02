from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from optimizer_platform.integrations.models.openai_compatible import (
    OpenAICompatibleModelBackend,
)


def test_openai_compatible_loopback_http_contract(monkeypatch) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    monkeypatch.setenv("TEST_MODEL_KEY", "test-only-secret")
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length)
            requests.append((self.path, self.headers, body))
            payload = json.dumps(
                {
                    "choices": [{"message": {"content": "mock-response"}}],
                    "usage": {
                        "prompt_tokens": 2,
                        "completion_tokens": 1,
                        "total_tokens": 3,
                    },
                    "cost_micro_usd": 125,
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        backend = OpenAICompatibleModelBackend(
            base_url=f"http://127.0.0.1:{server.server_port}/v1",
            api_key_env="TEST_MODEL_KEY",
            timeout=2,
        )
        result = backend.generate("hello", "mock-model")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert result.text == "mock-response"
    assert result.cost_micro_usd == 125
    assert result.usage is not None
    assert result.usage["total_tokens"] == 3
    assert len(requests) == 1
    path, headers, body = requests[0]
    assert path == "/v1/chat/completions"
    assert headers["Authorization"] == "Bearer test-only-secret"
    assert json.loads(body)["model"] == "mock-model"
