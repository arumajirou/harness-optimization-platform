"""Bounded OpenAI-compatible chat-completions backend.

External endpoints are denied by default. Loopback mock/local servers are the
safe default; an external endpoint requires an explicit operator opt-in.
The transport is injectable so contract tests never require a network or an
external SDK. Token usage is not treated as a monetary cost.
"""

from __future__ import annotations

import json
import os
import socket
import urllib.error
import urllib.request
from typing import Any, Callable, Mapping
from urllib.parse import urlparse

from optimizer_platform.contracts.capabilities import (
    CAP_COST_REPORTING,
    CAP_REASONING_SETTINGS,
    AdapterCapabilities,
    UnsupportedCapability,
)
from optimizer_platform.contracts.ports import ModelResponse


_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


class ModelBackendError(RuntimeError):
    """A model request failed without a safe automatic retry decision."""

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


class OpenAICompatibleModelBackend:
    def __init__(
        self,
        base_url: str | None = None,
        *,
        model_ref: str | None = None,
        api_key_env: str | None = None,
        timeout: float = 10.0,
        timeout_seconds: float | None = None,
        max_attempts: int = 1,
        allow_external: bool = False,
        reasoning_policy: Mapping[str, Any] | None = None,
        reasoning_supported: bool = False,
        input_price_micro_usd_per_token: int | None = None,
        output_price_micro_usd_per_token: int | None = None,
        opener: Any = None,
        cost_resolver: Callable[[Mapping[str, Any]], int | None] | None = None,
    ) -> None:
        if base_url is None:
            raise ValueError("base_url is required")
        parsed = urlparse(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("base_url must be an absolute HTTP(S) URL")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("base_url must not contain credentials")
        if parsed.query or parsed.fragment:
            raise ValueError("base_url must not contain a query or fragment")
        if not allow_external and parsed.hostname not in _LOOPBACK_HOSTS:
            raise ValueError("external model endpoints require explicit allow_external opt-in")
        selected_timeout = timeout_seconds if timeout_seconds is not None else timeout
        if (
            isinstance(selected_timeout, bool)
            or not isinstance(selected_timeout, (int, float))
            or selected_timeout <= 0
        ):
            raise ValueError("timeout must be positive")
        if isinstance(max_attempts, bool) or not isinstance(max_attempts, int) or max_attempts < 1:
            raise ValueError("max_attempts must be a positive integer")
        if reasoning_policy and not reasoning_supported:
            raise UnsupportedCapability("reasoning settings are not supported by this backend")
        if cost_resolver is not None and not callable(cost_resolver):
            raise TypeError("cost_resolver must be callable")
        self._base_url = base_url.rstrip("/")
        self._model_ref = model_ref
        self._api_key_env = api_key_env
        self._timeout = selected_timeout
        self._max_attempts = max_attempts
        self._reasoning_policy = dict(reasoning_policy or {})
        self._reasoning_supported = reasoning_supported
        self._input_price = input_price_micro_usd_per_token
        self._output_price = output_price_micro_usd_per_token
        self._opener = opener
        self._cost_resolver = cost_resolver

    def capabilities(self) -> AdapterCapabilities:
        supported = {CAP_COST_REPORTING}
        if self._reasoning_supported:
            supported.add(CAP_REASONING_SETTINGS)
        return AdapterCapabilities(frozenset(supported))

    @staticmethod
    def _connection_refused(exc: urllib.error.URLError) -> bool:
        reason = exc.reason
        return isinstance(reason, ConnectionRefusedError) or (
            isinstance(reason, OSError) and getattr(reason, "errno", None) == 111
        )

    def _payload(self, prompt: str, model_ref: str) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model_ref,
            "messages": [{"role": "user", "content": prompt}],
        }
        if self._reasoning_policy:
            payload["reasoning"] = dict(self._reasoning_policy)
        return payload

    @staticmethod
    def _validate_cost(cost: Any) -> int | None:
        if cost is not None and (
            isinstance(cost, bool) or not isinstance(cost, int) or cost < 0
        ):
            raise ModelBackendError("provider returned invalid cost_micro_usd")
        return cost

    def _cost(self, payload: dict[str, Any], usage: dict[str, Any]) -> tuple[int | None, str]:
        if self._cost_resolver is not None:
            cost = self._validate_cost(self._cost_resolver(payload))
            return cost, "cost_resolver" if cost is not None else "unknown"
        reported = payload.get("cost_micro_usd")
        if reported is not None:
            return self._validate_cost(reported), "provider_reported_cost"
        prompt_tokens = usage.get("prompt_tokens")
        completion_tokens = usage.get("completion_tokens")
        if (
            self._input_price is not None
            and self._output_price is not None
            and isinstance(prompt_tokens, int)
            and isinstance(completion_tokens, int)
        ):
            return (
                prompt_tokens * self._input_price + completion_tokens * self._output_price,
                "configured_token_pricing",
            )
        if usage:
            return None, "provider_usage_unpriced"
        return None, "unknown"

    def _parse_response(self, body: bytes, model_ref: str) -> ModelResponse:
        try:
            payload = json.loads(body)
            content = payload["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ModelBackendError("invalid chat-completions response; request state is unknown") from exc
        if not isinstance(content, str):
            raise ModelBackendError("unsupported non-text chat-completions content")
        raw_usage = payload.get("usage")
        usage = (
            {key: raw_usage[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens") if key in raw_usage}
            if isinstance(raw_usage, dict)
            else {}
        )
        cost, basis = self._cost(payload, usage)
        response_model = payload.get("model", model_ref)
        if not isinstance(response_model, str) or not response_model:
            response_model = model_ref
        raw_request_id = payload.get("id")
        request_id = raw_request_id if isinstance(raw_request_id, str) and raw_request_id else None
        return ModelResponse(
            text=content,
            model_ref=response_model,
            cost_micro_usd=cost,
            usage=usage or None,
            cost_basis=basis,
            request_id=request_id,
        )

    def _open(self, request: urllib.request.Request):
        if self._opener is None:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            return opener.open(request, timeout=self._timeout)
        if hasattr(self._opener, "open"):
            return self._opener.open(request, timeout=self._timeout)
        if callable(self._opener):
            return self._opener(request, timeout=self._timeout)
        raise TypeError("opener must be callable or provide open()")

    def generate(self, prompt: str, model_ref: str | None = None) -> ModelResponse:
        if not isinstance(prompt, str):
            raise TypeError("prompt must be a string")
        selected_model = model_ref or self._model_ref
        if not isinstance(selected_model, str) or not selected_model:
            raise ValueError("model_ref is required")
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if self._api_key_env is not None:
            api_key = os.environ.get(self._api_key_env)
            if not api_key:
                raise RuntimeError(f"set {self._api_key_env} before calling the model backend")
            headers["Authorization"] = f"Bearer {api_key}"
        request = urllib.request.Request(
            self._base_url + "/chat/completions",
            data=json.dumps(self._payload(prompt, selected_model), separators=(",", ":")).encode(),
            headers=headers,
            method="POST",
        )
        for attempt in range(self._max_attempts):
            try:
                with self._open(request) as response:
                    return self._parse_response(response.read(), selected_model)
            except urllib.error.HTTPError as exc:
                raise ModelBackendError(f"model HTTP {exc.code}; request state is unknown") from exc
            except (TimeoutError, socket.timeout) as exc:
                raise ModelBackendError("model timeout; request state is unknown") from exc
            except urllib.error.URLError as exc:
                if self._connection_refused(exc) and attempt + 1 < self._max_attempts:
                    continue
                if self._connection_refused(exc):
                    raise ModelBackendError("model connection refused; no request was accepted", retryable=True) from exc
                raise ModelBackendError("model network error; request state is unknown") from exc
            except ConnectionRefusedError as exc:
                if attempt + 1 < self._max_attempts:
                    continue
                raise ModelBackendError("model connection refused; no request was accepted", retryable=True) from exc
            except OSError as exc:
                raise ModelBackendError("model network error; request state is unknown") from exc
        raise AssertionError("unreachable")
