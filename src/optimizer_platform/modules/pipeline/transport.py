"""P0-1/P0-3: OpenAI-compatible Chat Completions transport and a GPU lease
with fail-closed quarantine.

Transport contract (verified Basalt/local-router shape): POST {base_url}
with {"model", "messages", "stream", ...options}; streaming parses SSE
``data:`` lines until ``[DONE]``; non-2xx and malformed bodies raise
``ProviderError`` (redacted, bounded). Missing model/messages are rejected
client-side before any network I/O.

GpuLease: exactly one inference request may be in flight. Cancellation of
the asyncio side does NOT terminate the HTTP request, so the lease stays
held until the transport call returns. If termination cannot be confirmed
(shutdown grace exceeded), the lease is quarantined and every subsequent
GPU request fails closed.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

from optimizer_platform.modules.reasoning.memory import _strip

MAX_ERROR_SNIPPET = 200


class ProviderError(Exception):
    """Provider-side failure (HTTP error, invalid response, timeout)."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class ChatMessage:
    role: str
    content: str


def validate_payload(model: str, messages: list[ChatMessage]) -> None:
    if not model:
        raise ValueError("model is required for a Chat Completions request")
    if not messages:
        raise ValueError("messages must not be empty")
    for message in messages:
        if message.role not in ("system", "user", "assistant"):
            raise ValueError(f"invalid role {message.role!r}")
        if not isinstance(message.content, str):
            raise TypeError("message content must be a string")


class ChatCompletionsTransport:
    def __init__(
        self, base_url: str, model: str, timeout_s: float = 30.0, stream: bool = False
    ):
        self.base_url = base_url
        self.model = model
        self.timeout_s = timeout_s
        self.stream = stream

    def _request_body(self, messages: list[ChatMessage], options: dict | None) -> dict:
        body: dict = {
            "model": self.model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "stream": self.stream,
        }
        if options:
            body.update(options)
        return body

    def complete(
        self,
        messages: list[ChatMessage],
        options: dict | None = None,
        job_id: str | None = None,
    ) -> str:
        validate_payload(self.model, messages)
        body = self._request_body(messages, options)
        headers = {"Content-Type": "application/json"}
        if job_id:
            # client-side request/job correlation for telemetry (Basalt and
            # other OpenAI-compatible servers ignore unknown headers)
            headers["X-Job-Id"] = job_id
        request = urllib.request.Request(
            self.base_url,
            data=json.dumps(body).encode(),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
                raw = response.read()
                status = int(getattr(response, "status", 200))
        except urllib.error.HTTPError as exc:
            snippet = _strip(exc.read().decode("utf-8", "replace")[:MAX_ERROR_SNIPPET])
            raise ProviderError(
                f"provider HTTP {exc.code}: {snippet}", status=exc.code
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ProviderError(
                f"provider transport failure: {_strip(str(exc))}"
            ) from exc
        if status >= 400:
            raise ProviderError(f"provider HTTP {status}", status=status)
        if self.stream:
            return _parse_sse(raw)
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ProviderError("invalid provider response: not JSON") from exc
        if isinstance(payload, dict) and "error" in payload:
            raise ProviderError(
                f"provider error body: {_strip(json.dumps(payload['error'])[:MAX_ERROR_SNIPPET])}"
            )
        try:
            content = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError(
                "invalid provider response: missing choices/message/content"
            ) from exc
        if not isinstance(content, str):
            raise ProviderError("invalid provider response: content is not a string")
        return content


def _parse_sse(raw: bytes) -> str:
    parts: list[str] = []
    for line in raw.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        data = line[len("data:") :].strip()
        if data == "[DONE]":
            break
        try:
            chunk = json.loads(data)
        except json.JSONDecodeError:
            continue
        choices = chunk.get("choices") or []
        if not choices:
            continue
        delta = choices[0].get("delta") or {}
        content = delta.get("content")
        if isinstance(content, str):
            parts.append(content)
    if not parts:
        raise ProviderError("invalid provider response: empty SSE stream")
    return "".join(parts)


class GpuLease:
    """Single in-flight inference request; quarantine on unconfirmed stop."""

    def __init__(self) -> None:
        self._lock = threading.Condition()
        self._held = False
        self._quarantined = False
        self._reason: str | None = None

    @property
    def quarantined(self) -> bool:
        return self._quarantined

    def acquire(self, timeout_s: float) -> bool:
        deadline = time.monotonic() + timeout_s
        with self._lock:
            if self._quarantined:
                return False
            while self._held:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._lock.wait(remaining)
            self._held = True
            return True

    def release(self) -> None:
        with self._lock:
            self._held = False
            self._lock.notify_all()

    def quarantine(self, reason: str) -> None:
        with self._lock:
            self._quarantined = True
            self._reason = _strip(reason)

    def wait_until_free(self, timeout_s: float) -> bool:
        deadline = time.monotonic() + timeout_s
        with self._lock:
            while self._held:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._lock.wait(remaining)
            return True
