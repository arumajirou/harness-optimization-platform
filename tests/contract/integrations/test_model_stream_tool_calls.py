"""Debt2 (F10 unresolved) evidence: SSE stream + tool_calls for openai_compatible.

Transport class: every execution below is **simulated loopback HTTP**
(ThreadingHTTPServer on 127.0.0.1, the test_model_execution_policy convention).
Zero-communication / no-retry claims are proven by the server-side request
counter, never by the absence of exceptions.  Real local servers and external
APIs (A15; gates G1/G2/G5) are NOT permitted in this run — the live API
credential is invalid (G1 401) — so live stream / live tool-call evidence is
recorded NOT_RUN in var/runs/acceptance-followup-20261228/debt2-report.md;
nothing in this file claims live evidence.

Contract map (debt2 brief / FOLLOWUP_TDD F10 / A06):

| # | scenario                                   | transport          | proof                     |
|---|--------------------------------------------|--------------------|---------------------------|
| 1 | stream normal: delta aggregation + usage   | simulated loopback | server count == 1         |
| 2 | stream mid-disconnect -> unknown, no retry | simulated loopback | server count == 1         |
| 3 | tool call single -> structured, no fabric. | simulated loopback | server count == 1         |
| 4 | tool call fragments merge by index         | simulated loopback | server count == 1         |
| 5 | stream usage aggregation -> token pricing  | simulated loopback | server count == 1         |
| 6 | counter: malformed SSE -> rejected         | simulated loopback | server count == 1         |
| 7 | counter: tool call args corrupt -> no fab. | simulated loopback | server count == 1         |
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from optimizer_platform.integrations.models.openai_compatible import (
    ModelBackendError,
    OpenAICompatibleModelBackend,
)

_TRANSPORT = "simulated_loopback"


# --- SSE assembly helpers (json.dumps avoids hand-escaping bugs) --------------


def _sse_body(*events: dict[str, Any] | str) -> bytes:
    out: list[str] = []
    for event in events:
        if isinstance(event, str):
            out.append(f"data: {event}\n\n")
        else:
            out.append("data: " + json.dumps(event, separators=(",", ":")) + "\n\n")
    return "".join(out).encode()


def _delta(delta: dict[str, Any], *, finish: str | None = None) -> dict[str, Any]:
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def _stream_ok() -> bytes:
    return _sse_body(
        {
            "id": "chatcmpl-stream",
            "model": "model-stream-ok",
            "choices": [
                {
                    "index": 0,
                    "delta": {"role": "assistant", "content": "Hel"},
                    "finish_reason": None,
                }
            ],
        },
        {
            "id": "chatcmpl-stream",
            "model": "model-stream-ok",
            "choices": [
                {"index": 0, "delta": {"content": "lo"}, "finish_reason": None}
            ],
        },
        {
            "id": "chatcmpl-stream",
            "model": "model-stream-ok",
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        },
        {
            "id": "chatcmpl-stream",
            "model": "model-stream-ok",
            "choices": [],
            "usage": {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3},
        },
        "[DONE]",
    )


def _stream_tool_single() -> bytes:
    return _sse_body(
        _delta(
            {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "lookup", "arguments": "{}"},
                    }
                ]
            }
        ),
        _delta({}, finish="tool_calls"),
        "[DONE]",
    )


def _stream_tool_fragments() -> bytes:
    # call_a (index 0) arguments split mid-token across three chunks;
    # call_b (index 1) arrives whole.  Merged by index, ordered by index.
    return _sse_body(
        _delta(
            {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "call_a",
                        "type": "function",
                        "function": {"name": "search", "arguments": '{"que'},
                    }
                ]
            }
        ),
        _delta({"tool_calls": [{"index": 0, "function": {"arguments": 'ry":"w'}}]}),
        _delta(
            {
                "tool_calls": [
                    {
                        "index": 1,
                        "id": "call_b",
                        "type": "function",
                        "function": {"name": "get_time", "arguments": "{}"},
                    }
                ]
            }
        ),
        _delta({"tool_calls": [{"index": 0, "function": {"arguments": 'eather"}'}}]}),
        _delta({}, finish="tool_calls"),
        "[DONE]",
    )


def _stream_malformed() -> bytes:
    return (
        b'data: {"choices":[{"index":0,"delta":{"content":"ok"},"finish_reason":null}]}\n\n'
        b"data: {not valid json\n\n"
        b"data: [DONE]\n\n"
    )


def _stream_tool_corrupt() -> bytes:
    # arguments fragments concatenate to invalid JSON: the backend must report
    # the raw concatenation verbatim, never invent a value or a tool result.
    return _sse_body(
        _delta(
            {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "call_x",
                        "type": "function",
                        "function": {"name": "calc", "arguments": '{"a":1'},
                    }
                ]
            }
        ),
        _delta({"tool_calls": [{"index": 0, "function": {"arguments": "BROKEN"}}]}),
        _delta({}, finish="tool_calls"),
        "[DONE]",
    )


def _behavior(parsed: dict[str, Any]) -> tuple[int, str, bytes] | None:
    model = parsed.get("model", "")
    if model == "model-stream-ok":
        return 200, "text/event-stream", _stream_ok()
    if model == "model-stream-tool":
        return 200, "text/event-stream", _stream_tool_single()
    if model == "model-stream-tool-frag":
        return 200, "text/event-stream", _stream_tool_fragments()
    if model == "model-stream-malformed":
        return 200, "text/event-stream", _stream_malformed()
    if model == "model-stream-tool-corrupt":
        return 200, "text/event-stream", _stream_tool_corrupt()
    return None


# --- loopback mock server (test_model_execution_policy convention) -----------


@contextmanager
def _loopback_server() -> Iterator[tuple[int, list[dict[str, Any]]]]:
    requests: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length)
            try:
                parsed = json.loads(body)
            except ValueError:
                parsed = {}
            requests.append(
                {"path": self.path, "payload": parsed, "headers": dict(self.headers)}
            )
            if parsed.get("model") == "model-stream-cut":
                # Mid-stream disconnect: declare a full Content-Length, write a
                # single SSE chunk, then drop the connection.  The client sees
                # http.client.IncompleteRead (a real interrupted stream).
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", "200")
                self.end_headers()
                try:
                    self.wfile.write(
                        b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n'
                    )
                    self.wfile.flush()
                except OSError:
                    pass
                self.close_connection = True
                return
            outcome = _behavior(parsed)
            if outcome is None:
                return
            status, content_type, payload = outcome
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port, requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _backend(port: int, **kwargs: Any) -> OpenAICompatibleModelBackend:
    return OpenAICompatibleModelBackend(
        base_url=f"http://127.0.0.1:{port}/v1",
        timeout=kwargs.pop("timeout", 2.0),
        **kwargs,
    )


# --- 1. stream normal: delta aggregation + usage option ----------------------


def test_stream_normal_aggregates_deltas_and_requests_usage(
    monkeypatch,
) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    with _loopback_server() as (port, requests):
        response = _backend(port).generate("hello", "model-stream-ok", stream=True)

        assert response.text == "Hello"
        assert response.finish_reason == "stop"
        assert response.request_id == "chatcmpl-stream"
        assert response.usage == {
            "prompt_tokens": 2,
            "completion_tokens": 1,
            "total_tokens": 3,
        }
        assert response.tool_calls is None
        assert len(requests) == 1
        # The backend requested streaming with usage aggregation.
        assert requests[0]["payload"]["stream"] is True
        assert requests[0]["payload"]["stream_options"] == {"include_usage": True}
        assert requests[0]["headers"].get("Accept") == "text/event-stream"


# --- 2. counter A: mid-stream disconnect -> unknown, no blind retry ----------


def test_stream_mid_disconnect_is_state_unknown_without_retry(
    monkeypatch,
) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    with _loopback_server() as (port, requests):
        with pytest.raises(ModelBackendError) as raised:
            _backend(port).generate("hello", "model-stream-cut", stream=True)
        assert raised.value.retryable is False
        assert "state is unknown" in str(raised.value)
        # max_attempts defaults to 1: the interrupted stream was never resent.
        assert len(requests) == 1


# --- 3. tool call single -> structured field, no fabrication -----------------


def test_stream_tool_call_single_is_structured_without_fabrication(
    monkeypatch,
) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    with _loopback_server() as (port, requests):
        response = _backend(port).generate("hello", "model-stream-tool", stream=True)

        assert response.text == ""
        assert response.finish_reason == "tool_calls"
        assert response.tool_calls is not None
        assert len(response.tool_calls) == 1
        call = response.tool_calls[0]
        assert call.id == "call_1"
        assert call.name == "lookup"
        assert call.arguments == "{}"
        assert len(requests) == 1


# --- 4. tool call fragments merge by index ----------------------------------


def test_stream_tool_call_fragments_merge_by_index(monkeypatch) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    with _loopback_server() as (port, requests):
        response = _backend(port).generate(
            "hello", "model-stream-tool-frag", stream=True
        )

        assert response.tool_calls is not None
        assert len(response.tool_calls) == 2
        first, second = response.tool_calls
        # Ordered by index; arguments fragments concatenated in order.
        assert first.id == "call_a"
        assert first.name == "search"
        assert first.arguments == '{"query":"weather"}'
        assert second.id == "call_b"
        assert second.name == "get_time"
        assert second.arguments == "{}"
        assert response.finish_reason == "tool_calls"
        assert len(requests) == 1


# --- 5. stream usage aggregation -> token pricing ----------------------------


def test_stream_usage_aggregation_determines_cost(monkeypatch) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    with _loopback_server() as (port, requests):
        unpriced = _backend(port).generate("hello", "model-stream-ok", stream=True)
        assert unpriced.cost_micro_usd is None
        assert unpriced.cost_basis == "provider_usage_unpriced"
        assert unpriced.usage == {
            "prompt_tokens": 2,
            "completion_tokens": 1,
            "total_tokens": 3,
        }

        priced = _backend(
            port, input_price_micro_usd_per_token=3, output_price_micro_usd_per_token=5
        ).generate("hello", "model-stream-ok", stream=True)
        assert priced.cost_micro_usd == 2 * 3 + 1 * 5
        assert priced.cost_basis == "configured_token_pricing"
        assert len(requests) == 2


# --- 6. counter B: malformed SSE -> rejected --------------------------------


def test_stream_malformed_sse_is_rejected(monkeypatch) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    with _loopback_server() as (port, requests):
        with pytest.raises(ModelBackendError) as raised:
            _backend(port).generate("hello", "model-stream-malformed", stream=True)
        assert raised.value.retryable is False
        assert "malformed" in str(raised.value)
        # Rejected, never retried and never fabricated into a response.
        assert len(requests) == 1


# --- 7. counter C: tool call args corrupt -> no fabrication ------------------


def test_stream_tool_call_corrupt_arguments_are_not_fabricated(
    monkeypatch,
) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    with _loopback_server() as (port, requests):
        response = _backend(port).generate(
            "hello", "model-stream-tool-corrupt", stream=True
        )

        assert response.tool_calls is not None
        assert len(response.tool_calls) == 1
        call = response.tool_calls[0]
        # The raw concatenation is reported verbatim; no value is invented and
        # no tool result is fabricated.
        assert call.id == "call_x"
        assert call.name == "calc"
        assert call.arguments == '{"a":1BROKEN'
        assert len(requests) == 1
