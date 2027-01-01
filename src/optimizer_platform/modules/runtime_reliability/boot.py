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
    def __init__(self, steps: list[tuple[str, Callable[[], bool]]], max_retries: int = 2):
        self.steps = steps
        self.max_retries = max_retries

    def run(self) -> BootResult:
        results: list[StepResult] = []
        for name, check in self.steps:
            ok = False
            attempts = 0
            while attempts <= self.max_retries:
                attempts += 1
                ok = bool(check())
                if ok:
                    break
            results.append(StepResult(name, ok, attempts))
            if not ok:
                return BootResult("BLOCKED", name, tuple(results))
        return BootResult("READY", None, tuple(results))