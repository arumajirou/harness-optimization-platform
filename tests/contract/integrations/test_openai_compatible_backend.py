import importlib
import io
import json
import urllib.error

import pytest

from optimizer_platform.contracts.capabilities import CAP_COST_REPORTING
from optimizer_platform.contracts.ports import ModelBackend


class _Response:
    def __init__(self, payload):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps(self._payload).encode("utf-8")


class _Opener:
    def __init__(self, payload=None, error=None):
        self.payload = payload
        self.error = error
        self.requests = []

    def open(self, request, timeout):
        self.requests.append((request, timeout))
        if self.error is not None:
            raise self.error
        return _Response(self.payload)


def test_openai_compatible_backend_posts_chat_completion_and_parses_response():
    module = importlib.import_module(
        "optimizer_platform.integrations.models.openai_compatible"
    )
    opener = _Opener(
        {
            "model": "model-a",
            "choices": [{"message": {"content": "hello"}}],
        }
    )
    backend = module.OpenAICompatibleModelBackend(
        "http://127.0.0.1:8000/v1", opener=opener
    )

    response = backend.generate("prompt", "model-a")

    assert response.text == "hello"
    assert response.model_ref == "model-a"
    assert response.cost_micro_usd is None
    request, timeout = opener.requests[0]
    assert request.full_url == "http://127.0.0.1:8000/v1/chat/completions"
    assert json.loads(request.data) == {
        "model": "model-a",
        "messages": [{"role": "user", "content": "prompt"}],
    }
    assert timeout == 10.0
    assert isinstance(backend, ModelBackend)


def test_cost_is_reported_only_by_an_explicit_resolver():
    module = importlib.import_module(
        "optimizer_platform.integrations.models.openai_compatible"
    )
    opener = _Opener({"choices": [{"message": {"content": "ok"}}]})
    backend = module.OpenAICompatibleModelBackend(
        "http://127.0.0.1:8000/v1",
        opener=opener,
        cost_resolver=lambda _payload: 7,
    )

    assert backend.capabilities().supports(frozenset({CAP_COST_REPORTING}))
    assert backend.generate("prompt", "model-a").cost_micro_usd == 7


def test_transport_error_does_not_expose_response_payload():
    module = importlib.import_module(
        "optimizer_platform.integrations.models.openai_compatible"
    )
    error = urllib.error.HTTPError(
        "http://127.0.0.1:8000/v1/chat/completions",
        500,
        "server error",
        hdrs=None,
        fp=io.BytesIO(b"secret response payload"),
    )
    backend = module.OpenAICompatibleModelBackend(
        "http://127.0.0.1:8000/v1", opener=_Opener(error=error)
    )

    with pytest.raises(module.ModelBackendError) as raised:
        backend.generate("prompt", "model-a")

    assert "secret response payload" not in str(raised.value)
    assert "500" in str(raised.value)
