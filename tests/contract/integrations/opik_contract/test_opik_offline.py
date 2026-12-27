from __future__ import annotations

import gzip
import json
import threading
from importlib.metadata import version
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from optimizer_platform.contracts.events import Event
from optimizer_platform.integrations.telemetry.opik import OpikEventSink


def test_fixed_version_opik_offline_loopback_contract(monkeypatch) -> None:
    opik = pytest.importorskip("opik")
    assert version("opik") == "2.5.16"
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    monkeypatch.setenv("OPIK_CONNECTION_MONITOR_PING_INTERVAL", "3600")
    monkeypatch.setenv("OPIK_REPLAY_TICK_INTERVAL", "3600")
    monkeypatch.setenv("OPIK_ANALYTICS_ENABLE", "false")
    monkeypatch.setenv("OPIK_SENTRY_ENABLE", "false")
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def _handle(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length) if length else b""
            requests.append((self.command, self.path, self.headers, body))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        do_GET = _handle
        do_POST = _handle
        do_PATCH = _handle

        def log_message(self, *args) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client = opik.Opik(
            host=f"http://127.0.0.1:{server.server_port}",
            api_key="test-only",
            project_name="test-project",
            batching=False,
        )
        sink = OpikEventSink(client=client, project_name="test-project", timeout=2)
        event = Event(
            event_id="event-1",
            experiment_id="exp-1",
            kind="trial_finished",
            payload={"api_key": "do-not-send", "value": 1},
        )
        assert sink.append(event) is True
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert [request[0] for request in requests] == ["POST", "PATCH"]
    bodies = []
    for _, _, headers, body in requests:
        if headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
        bodies.append(body.decode("utf-8"))
    assert all("do-not-send" not in body for body in bodies)
    assert any("[REDACTED]" in body for body in bodies)
    assert any("exp-1" in body for body in bodies)
    assert all(json.loads(body) is not None for body in bodies)
