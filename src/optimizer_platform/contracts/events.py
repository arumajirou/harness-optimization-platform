"""Event/evidence storage contract."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Event:
    experiment_id: str
    kind: str  # e.g. trial_started, trial_finished, promotion, rollback, telemetry
    payload: dict[str, Any] = field(default_factory=dict)
    event_id: str = ""
