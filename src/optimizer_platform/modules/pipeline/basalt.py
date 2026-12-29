"""Read-only Basalt runtime telemetry and request/job correlation (issue #53).

Basalt owns GPU admission (AdmissionQueue, slot management, KV admission
control). This module NEVER schedules inference — it reuses the existing
Basalt scheduler: it fetches /v1/status read-only for telemetry and
correlates client job IDs with monotonic request spans so GPU/CPU overlap
can be measured against the real scheduler (requirement 10/11).
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass

from optimizer_platform.modules.reasoning.memory import _strip


class BasaltStatusError(Exception):
    """Basalt /v1/status unavailable or invalid (read-only telemetry)."""


@dataclass(frozen=True)
class BasaltStatus:
    loaded: bool
    concurrency_running: int
    concurrency_queued: int
    serving_slots: int
    requests_total: int
    raw: dict


def fetch_status(base_url: str, timeout_s: float = 5.0) -> BasaltStatus:
    """GET /v1/status (read-only). Never mutates Basalt state."""
    url = base_url.rstrip("/") + "/v1/status"
    try:
        with urllib.request.urlopen(url, timeout=timeout_s) as response:
            payload = json.loads(response.read())
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise BasaltStatusError(
            f"basalt status unavailable: {_strip(str(exc))}"
        ) from exc
    if not isinstance(payload, dict):
        raise BasaltStatusError("basalt status payload is not an object")
    concurrency = payload.get("concurrency") or {}
    activity = payload.get("activity") or {}
    try:
        return BasaltStatus(
            loaded=bool(payload.get("loaded")),
            concurrency_running=int(concurrency.get("running", 0)),
            concurrency_queued=int(concurrency.get("queued", 0)),
            serving_slots=int(concurrency.get("serving", 0)),
            requests_total=int(activity.get("requests", 0)),
            raw=payload,
        )
    except (TypeError, ValueError) as exc:
        raise BasaltStatusError(
            f"basalt status fields invalid: {_strip(str(exc))}"
        ) from exc


@dataclass(frozen=True)
class CorrelatedSpan:
    """Monotonic request span correlated with a client job id and Basalt's
    request counter (delta = requests Basalt served for this job)."""

    job_id: str
    start: float
    end: float
    basalt_requests_before: int | None = None
    basalt_requests_after: int | None = None

    @property
    def duration_s(self) -> float:
        return self.end - self.start

    @property
    def requests_delta(self) -> int | None:
        if self.basalt_requests_before is None or self.basalt_requests_after is None:
            return None
        return self.basalt_requests_after - self.basalt_requests_before
