"""Independent Agent Lightning training contract behind an injected client.

This adapter is disabled by default and is not connected to candidate promotion.
The fake-client tests do not establish a real Agent Lightning connection.
"""

from __future__ import annotations

from typing import Any

from optimizer_platform.contracts.capabilities import AdapterCapabilities
from optimizer_platform.contracts.training import TrainingRequest, TrainingResult


class AgentLightningTraining:
    """Start training only through the explicit, independent training port."""

    def __init__(self, client: Any, *, enabled: bool = False) -> None:
        if not isinstance(enabled, bool):
            raise TypeError("enabled must be boolean")
        self._client = client
        self._enabled = enabled

    def capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities()

    def start(self, request: TrainingRequest) -> TrainingResult:
        if not self._enabled:
            return TrainingResult(status="NOT_RUN", reason="disabled")
        try:
            result = self._client.train(request)
        except Exception as exc:  # noqa: BLE001  # intentional best-effort guard; failure must not propagate
            # Do not propagate client messages that may contain secrets.
            return TrainingResult(status="FAILED", reason=type(exc).__name__)
        if not isinstance(result, TrainingResult):
            raise TypeError("training client must return TrainingResult")
        return result
