from __future__ import annotations

from urllib.error import URLError

import pytest

from optimizer_platform.integrations.models.openai_compatible import (
    ModelBackendError,
    OpenAICompatibleModelBackend,
)


class FakeResponse:
    def __init__(self, payload: dict) -> None:
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args) -> None:
        return None

    def read(self) -> bytes:
        import json

        return json.dumps(self.payload).encode()


def _payload() -> dict:
    return {
        "choices": [{"message": {"content": "ok"}}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
    }


def test_openai_compatible_records_usage_and_explicit_cost() -> None:
    calls = []

    def opener(request, timeout):
        calls.append((request, timeout))
        return FakeResponse(dict(_payload(), cost_micro_usd=700))

    backend = OpenAICompatibleModelBackend(
        base_url="http://127.0.0.1:8000/v1",
        api_key_env=None,
        opener=opener,
        timeout=2,
    )
    result = backend.generate("hello", "model-a")

    assert result.text == "ok"
    assert result.cost_micro_usd == 700
    assert result.usage is not None
    assert result.usage["total_tokens"] == 5
    assert result.cost_basis == "provider_reported_cost"
    request, timeout = calls[0]
    assert timeout == 2
    assert request.full_url.endswith("/chat/completions")
    assert b'"model":"model-a"' in request.data


def test_openai_compatible_timeout_is_not_retried() -> None:
    calls = []

    def opener(request, timeout):
        calls.append(request)
        raise TimeoutError("request may have started")

    backend = OpenAICompatibleModelBackend(
        base_url="http://127.0.0.1:8000/v1",
        api_key_env=None,
        opener=opener,
        max_attempts=3,
    )
    with pytest.raises(ModelBackendError):
        backend.generate("hello", "model-a")
    assert len(calls) == 1


def test_openai_compatible_retries_only_connection_refused() -> None:
    calls = []

    def opener(request, timeout):
        calls.append(request)
        if len(calls) == 1:
            raise URLError(ConnectionRefusedError("refused"))
        return FakeResponse(_payload())

    backend = OpenAICompatibleModelBackend(
        base_url="http://127.0.0.1:8000/v1",
        api_key_env=None,
        opener=opener,
        max_attempts=2,
    )
    result = backend.generate("hello", "model-a")
    assert result.text == "ok"
    assert len(calls) == 2


def test_openai_compatible_unpriced_usage_remains_unknown() -> None:
    backend = OpenAICompatibleModelBackend(
        base_url="http://127.0.0.1:8000/v1",
        api_key_env=None,
        opener=lambda request, timeout: FakeResponse(_payload()),
    )
    result = backend.generate("hello", "model-a")
    assert result.cost_micro_usd is None
    assert result.cost_basis == "provider_usage_unpriced"
