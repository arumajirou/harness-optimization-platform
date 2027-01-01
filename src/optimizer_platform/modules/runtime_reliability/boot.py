"""Phase D — Boot Recovery Coordinator: ordered verification with bounded
retries; BLOCKED stops the sequence (healthy services are never restarted by
the coordinator itself)."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class StepResult:
    name: str
    ok: bool
    attempts: int


@dataclass(frozen=True)
class BootResult:
    status: str  # READY | BLOCKED
    blocked_at: str | None
    results: tuple[StepResult, ...]


class BootRecoveryCoordinator:
    def __init__(
        self,
        steps: list[tuple[str, Callable[[], bool]]],
        required_order: list[str] | None = None,
        max_retries: int = 2,
    ):
        if required_order is None:
            required_order = [
                "boot_id",
                "gpu_driver_health",
                "gpu_lease_integrity",
                "basalt_health",
                "router_health",
                "model_identity",
                "endpoint_readiness",
                "client_configuration",
                "api_smoke_test",
            ]
        names = [name for name, _ in steps]
        if not required_order or names != required_order or len(set(names)) != len(names):
            raise ValueError("boot checks must exactly match the required order")
        if max_retries < 0:
            raise ValueError("max_retries must be non-negative")
        self.steps = tuple(steps)
        self.max_retries = max_retries

    def run(self) -> BootResult:
        results: list[StepResult] = []
        for name, check in self.steps:
            ok = False
            attempts = 0
            while attempts <= self.max_retries:
                attempts += 1
                try:
                    ok = bool(check())
                except Exception:  # noqa: BLE001 -- a failed health check consumes a retry
                    ok = False
                if ok:
                    break
            results.append(StepResult(name, ok, attempts))
            if not ok:
                return BootResult("BLOCKED", name, tuple(results))
        return BootResult("READY", None, tuple(results))
