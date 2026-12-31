"""Health & recovery controller: readiness + inference probes with per-model
startup timeouts from the registry (runtime hardening Task 7).

Probes are injected callables (loopback HTTP in production, fakes in tests);
no SDK dependency. Failure counts feed the residency core's CircuitBreaker.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from optimizer_platform.modules.operations.model_registry import ModelRegistry


class HealthChecker:
    def __init__(
        self,
        registry: ModelRegistry,
        *,
        probe_readiness: Callable[[str], bool],
        probe_inference: Callable[[str], bool],
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        poll_seconds: float = 1.0,
    ) -> None:
        self._registry = registry
        self._readiness = probe_readiness
        self._inference = probe_inference
        self._sleep = sleep
        self._clock = clock
        self._poll = poll_seconds
        self._failures: dict[str, int] = {}

    def _count_failure(self, model: str) -> None:
        self._failures[model] = self._failures.get(model, 0) + 1

    def wait_ready(self, model: str) -> bool:
        """Poll readiness until the model-specific startup timeout (bounded)."""
        entry = self._registry.get(model)
        if entry is None:
            return False
        deadline = self._clock() + entry.startup_timeout_seconds
        while self._clock() < deadline:
            if self._readiness(model):
                return True
            self._count_failure(model)
            self._sleep(self._poll)
        return False

    def check(self, model: str) -> dict:
        readiness = bool(self._readiness(model))
        inference = bool(self._inference(model)) if readiness else False
        if not readiness:
            self._count_failure(model)
        if readiness and not inference:
            self._count_failure(model)
        return {"readiness": readiness, "inference": inference}

    def probe_failure_counts(self) -> dict[str, int]:
        return dict(self._failures)
