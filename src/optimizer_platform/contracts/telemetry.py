"""Serializable telemetry boundary result.

Telemetry is observational only.  The adapter returns an explicit delivery
status instead of allowing an observability failure to change an experiment
transaction.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class TelemetryResult:
    status: str  # DELIVERED | FAILED | NOT_RUN
    reason: str = ""

    def __post_init__(self) -> None:
        if self.status not in {"DELIVERED", "FAILED", "NOT_RUN"}:
            raise ValueError(f"invalid telemetry status: {self.status}")
