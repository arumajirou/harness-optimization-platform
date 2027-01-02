"""OpenCode transport: create session, send prompt, wait, read reply.  Tested against a local fake server."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import ClassVar

import pytest

from optimizer_platform.modules.operations.opencode_transport import OpenCodeTransport


class _Fake(BaseHTTPRequestHandler):
    calls: ClassVar[list] = []
    reply_text = "NEED_PERMISSION: push"

    def log_message(self, *args):
        pass

    def _send(self, code, body=b""):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode() if length else ""
        type(self).calls.append(
            ("POST", self.path, self.headers.get("Authorization"), body)
        )
        if self.path == "/api/session":
            self._send(200, json.dumps({"id": "ses_test"}).encode())
        elif self.path.endswith("/prompt"):
            self._send(202, b"{}")
        elif self.path.endswith("/wait"):
            self._send(204)
        else:
            self._send(404)

    def do_GET(self):
        type(self).calls.append(
            ("GET", self.path, self.headers.get("Authorization"), "")
        )
        if self.path.startswith("/api/session/ses_test/message"):
            record = {
                "data": [
                    {
                        "type": "assistant",
                        "content": [
                            {"type": "step-start"},
                            {"type": "text", "text": self.reply_text},
                        ],
                    }
                ],
                "cursor": {},
            }
            self._send(200, json.dumps(record).encode())
        else:
            self._send(404)


@pytest.fixture()
def server():
    _Fake.calls = []
    httpd = HTTPServer(("127.0.0.1", 0), _Fake)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()
    httpd.server_close()


def test_send_creates_session_then_prompts_waits_and_reads_reply(server, monkeypatch):
    monkeypatch.setenv("OPENCODE_SERVER_PASSWORD", "secret-value")
    transport = OpenCodeTransport(server)
    reply = transport.send("fix the tests")
    paths = [(m, p) for m, p, _, _ in _Fake.calls]
    assert paths == [
        ("POST", "/api/session"),
        ("POST", "/api/session/ses_test/prompt"),
        ("POST", "/api/experimental/session/ses_test/wait"),
        ("GET", "/api/session/ses_test/message?limit=1&order=desc&type=assistant"),
    ]
    assert reply.text == "NEED_PERMISSION: push"
    assert json.loads(_Fake.calls[1][3])["text"] == "fix the tests"


def test_session_is_reused_across_turns(server, monkeypatch):
    monkeypatch.setenv("OPENCODE_SERVER_PASSWORD", "secret-value")
    transport = OpenCodeTransport(server)
    transport.send("one")
    transport.send("two")
    assert sum(1 for m, p, _, _ in _Fake.calls if p == "/api/session") == 1


def test_password_is_sent_as_basic_auth_and_never_in_the_reply(server, monkeypatch):
    monkeypatch.setenv("OPENCODE_SERVER_PASSWORD", "secret-value")
    transport = OpenCodeTransport(server)
    reply = transport.send("x")
    assert all(auth and auth.startswith("Basic ") for _, _, auth, _ in _Fake.calls)
    assert "secret-value" not in reply.text and "secret-value" not in repr(transport)


def test_non_loopback_host_is_refused():
    with pytest.raises(ValueError):
        OpenCodeTransport("http://192.168.1.10:4096")


def test_missing_password_is_an_error_not_a_silent_unauthenticated_call(
    server, monkeypatch
):
    monkeypatch.delenv("OPENCODE_SERVER_PASSWORD", raising=False)
    with pytest.raises(RuntimeError):
        OpenCodeTransport(server).send("x")


def test_reply_skips_non_text_parts_and_ignores_completion_records(server, monkeypatch):
    monkeypatch.setenv("OPENCODE_SERVER_PASSWORD", "secret-value")
    _Fake.reply_text = "OK"
    assert OpenCodeTransport(server).send("x").text == "OK"
