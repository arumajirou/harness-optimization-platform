"""HTTP transport from goal_run.make_turn() to a local OpenCode server.

Routes (confirmed on the device by a read-only check, OpenCode v2.6.5):
  POST /api/session                              create a session
  POST /api/session/{id}/prompt                  queue a prompt (returns before the agent finishes)
  POST /api/experimental/session/{id}/wait       block until the queued work completes (204)
  GET  /api/session/{id}/message?limit=1&order=desc&type=assistant   read the latest assistant message

Rules:
- Loopback hosts only.  The password is read from the environment at call time,
  is sent as HTTP Basic auth, and is never stored, printed or returned.
- Without type=assistant the server returns completion records (type "idle") and no text.
- The reply is the text of the "text" parts of the latest assistant message.  Other parts
  (e.g. step-start) are skipped, so the first element is never assumed to be the text.
"""

from __future__ import annotations

import base64
import json
import os
import urllib.request
from urllib.parse import urlparse

from optimizer_platform.modules.operations.goal_run import WorkerResponse

PASSWORD_ENV = "OPENCODE_SERVER_PASSWORD"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


class OpenCodeTransport:
    def __init__(
        self, base_url: str, username: str = "opencode", timeout: float = 600.0
    ) -> None:
        parsed = urlparse(base_url)
        if parsed.scheme != "http" or parsed.hostname not in LOOPBACK_HOSTS:
            raise ValueError("OpenCode transport accepts only http on a loopback host")
        self._base = base_url.rstrip("/")
        self._username = username
        self._timeout = timeout
        self._session_id: str | None = None

    def __repr__(self) -> str:
        return f"OpenCodeTransport(base={self._base!r}, session={self._session_id!r})"

    def _auth_header(self) -> str:
        password = os.environ.get(PASSWORD_ENV)
        if not password:
            raise RuntimeError(f"set {PASSWORD_ENV} to the OpenCode server password")
        token = base64.b64encode(f"{self._username}:{password}".encode()).decode()
        return f"Basic {token}"

    def _request(self, method: str, path: str, payload: dict | None = None) -> bytes:
        data = None if payload is None else json.dumps(payload).encode()
        request = urllib.request.Request(
            self._base + path,
            data=data,
            method=method,
            headers={
                "Authorization": self._auth_header(),
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(request, timeout=self._timeout) as response:
            return response.read()

    def _ensure_session(self) -> str:
        if self._session_id is None:
            body = json.loads(self._request("POST", "/api/session", {}) or b"{}")
            self._session_id = body["id"]
        return self._session_id

    def send(self, prompt: str) -> WorkerResponse:
        session = self._ensure_session()
        self._request("POST", f"/api/session/{session}/prompt", {"text": prompt})
        self._request("POST", f"/api/experimental/session/{session}/wait")
        record = json.loads(
            self._request(
                "GET",
                f"/api/session/{session}/message?limit=1&order=desc&type=assistant",
            )
        )
        parts = [
            part.get("text", "")
            for message in record.get("data", [])
            for part in message.get("content", [])
            if part.get("type") == "text"
        ]
        # R05: structured contract.  OpenCode exposes no finish_reason/usage on
        # this route — those stay UNKNOWN, never fabricated.
        return WorkerResponse(
            text="\n".join(parts),
            session_id=session,
            provider_id="opencode",
        )
