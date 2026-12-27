"""Standard-library client for OpenAI-compatible chat completion APIs.

The transport is injectable so contract tests never require a network or an
external SDK.  Token usage is not treated as a monetary cost.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

from optimizer_platform.contracts.capabilities import (
    CAP_COST_REPORTING,
    AdapterCapabilities,
)
from optimizer_platform.contracts.ports import ModelResponse


class ModelBackendError(RuntimeError):
    """A safe, payload-free error from the model transport."""


class OpenAICompatibleModelBackend:
    def __init__(
        self,
        base_url: str,
        *,
        opener: Any = None,
        timeout_seconds: float = 10.0,
        cost_resolver: Callable[[Mapping[str, Any]], int | None] | None = None,
    ) -> None:
        url = urlsplit(base_url)
        if url.scheme not in {"http", "https"} or not url.hostname:
            raise ValueError("base_url must be an absolute HTTP(S) URL")
        if url.username is not None or url.password is not None:
            raise ValueError("base_url must not contain credentials")
        if url.query or url.fragment:
            raise ValueError("base_url must not contain a query or fragment")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self._base_url = base_url.rstrip("/")
        self._opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self._timeout_seconds = timeout_seconds
        self._cost_resolver = cost_resolver

    def capabilities(self) -> AdapterCapabilities:
        if self._cost_resolver is None:
            return AdapterCapabilities()
        return AdapterCapabilities(frozenset({CAP_COST_REPORTING}))

    def generate(self, prompt: str, model_ref: str) -> ModelResponse:
        if not isinstance(model_ref, str) or not model_ref:
            raise ValueError("model_ref must be a non-empty string")
        if not isinstance(prompt, str):
            raise TypeError("prompt must be a string")
        payload = {
            "model": model_ref,
            "messages": [{"role": "user", "content": prompt}],
        }
        request = urllib.request.Request(
            f"{self._base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with self._opener.open(request, timeout=self._timeout_seconds) as response:
                body = response.read()
        except urllib.error.HTTPError as exc:
            raise ModelBackendError(f"model API returned HTTP {exc.code}") from None
        except (urllib.error.URLError, OSError) as exc:
            raise ModelBackendError(type(exc).__name__) from None
        try:
            result = json.loads(body)
            content = result["choices"][0]["message"]["content"]
            if not isinstance(content, str):
                raise TypeError
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            raise ModelBackendError("model API returned an invalid response") from None
        cost = None
        if self._cost_resolver is not None:
            cost = self._cost_resolver(result)
            if cost is not None and (
                isinstance(cost, bool) or not isinstance(cost, int) or cost < 0
            ):
                raise ValueError("cost resolver must return a non-negative integer or None")
        response_model = result.get("model", model_ref)
        if not isinstance(response_model, str) or not response_model:
            response_model = model_ref
        return ModelResponse(text=content, model_ref=response_model, cost_micro_usd=cost)
