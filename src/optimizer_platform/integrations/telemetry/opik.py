"""Optional Opik telemetry sink with explicit failure and redaction boundaries."""

from __future__ import annotations

import hashlib
import os
import uuid
from typing import Any

from optimizer_platform.contracts.capabilities import AdapterCapabilities
from optimizer_platform.contracts.events import Event
from optimizer_platform.contracts.telemetry import TelemetryResult
from optimizer_platform.integrations.telemetry.destination_policy import (
    TelemetryDestinationPolicy,
)

_SECRET_KEY_PARTS = (
    "secret",
    "api_key",
    "apikey",
    "token",
    "password",
    "authorization",
)


class TelemetryError(RuntimeError):
    """The upstream telemetry operation did not complete."""


def _trace_id(event_id: str) -> str:
    """Map an arbitrary event ID to a deterministic UUIDv7 for Opik."""

    raw = bytearray(hashlib.sha256(event_id.encode("utf-8")).digest()[:16])
    raw[6] = (raw[6] & 0x0F) | 0x70
    raw[8] = (raw[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(raw)))


def _redact(value: Any, key: str = "") -> Any:
    if any(part in key.lower() for part in _SECRET_KEY_PARTS):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {str(k): _redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact(item) for item in value]
    return value


class OpikEventSink:
    """Translate platform events to Opik traces without owning business state."""

    def __init__(
        self,
        *,
        client: Any | None = None,
        project_name: str = "harness-optimization-platform",
        host: str | None = None,
        timeout: float = 10.0,
        destination_policy: TelemetryDestinationPolicy | None = None,
    ) -> None:
        if timeout <= 0:
            raise ValueError("telemetry timeout must be positive")
        self._project_name = project_name
        self._timeout = timeout
        self._host = host
        self._destination_policy = destination_policy
        self._seen: set[str] = set()
        if client is None:
            try:
                import opik
            except ImportError as exc:  # pragma: no cover - optional dependency
                raise RuntimeError(
                    "Opik is not installed; install the pinned 'opik' extra"
                ) from exc
            client = opik.Opik(
                project_name=project_name,
                host=host or os.environ.get("OPIK_HOST"),
                api_key=os.environ.get("OPIK_API_KEY"),
                batching=False,
            )
        self._client = client

    def _check_destination(self) -> None:
        """Refuse before any communication when a destination policy is set."""

        if self._destination_policy is None:
            return
        decision = self._destination_policy.check(self._host)
        if not decision.allowed:
            raise TelemetryError(
                f"telemetry destination refused before send: {decision.reason}"
            )

    def append(self, event: Event) -> bool:
        """Send one event; return False only for an already-sent event ID."""

        if event.event_id in self._seen:
            return False
        self._check_destination()
        try:
            trace = self._client.trace(
                id=_trace_id(event.event_id),
                name=event.kind,
                input={
                    "experiment_id": event.experiment_id,
                    "payload": _redact(event.payload),
                },
                output={"recorded": True},
                metadata={
                    "source": "harness-optimization-platform",
                    "experiment_id": event.experiment_id,
                    "event_id": event.event_id,
                },
                project_name=self._project_name,
            )
            trace.end(output={"recorded": True})
            flushed = self._client.flush(timeout=max(1, int(self._timeout)))
            if flushed is False:
                raise TelemetryError("Opik flush did not complete")
        except TelemetryError:
            raise
        except Exception as exc:
            raise TelemetryError(
                f"Opik telemetry failed: {type(exc).__name__}"
            ) from exc
        self._seen.add(event.event_id)
        return True

    def flush(self) -> None:
        self._check_destination()
        try:
            self._client.flush(timeout=max(1, int(self._timeout)))
        except Exception as exc:
            raise TelemetryError(f"Opik flush failed: {type(exc).__name__}") from exc


class OpikTelemetry:
    """Best-effort event forwarding with failures isolated from business logic."""

    def __init__(self, client: Any, *, enabled: bool = False) -> None:
        if not isinstance(enabled, bool):
            raise TypeError("enabled must be boolean")
        self._client = client
        self._enabled = enabled

    def capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities()

    def record(self, event: Event) -> TelemetryResult:
        if not self._enabled:
            return TelemetryResult(status="NOT_RUN", reason="disabled")
        try:
            self._client.log_event(event)
        except Exception as exc:  # noqa: BLE001
            # Exception text can contain credentials or endpoint details.
            return TelemetryResult(status="FAILED", reason=type(exc).__name__)
        return TelemetryResult(status="DELIVERED")
