"""Opik telemetry behind an injected client boundary.

The injected client is a contract test double in the default verification path.
No Opik SDK is imported and no real telemetry connection is claimed.
"""

from __future__ import annotations

from typing import Any

from optimizer_platform.contracts.capabilities import AdapterCapabilities
from optimizer_platform.contracts.events import Event
from optimizer_platform.contracts.telemetry import TelemetryResult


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
        except Exception as exc:
            # Exception text can contain credentials or endpoint details.
            return TelemetryResult(status="FAILED", reason=type(exc).__name__)
        return TelemetryResult(status="DELIVERED")
