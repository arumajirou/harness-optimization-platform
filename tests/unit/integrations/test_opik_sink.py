from __future__ import annotations

from uuid import UUID

import pytest

from optimizer_platform.contracts.events import Event
from optimizer_platform.integrations.telemetry.opik import OpikEventSink, TelemetryError


class FakeTrace:
    def __init__(self, client, kwargs) -> None:
        self.client = client
        self.kwargs = kwargs

    def end(self, **kwargs) -> None:
        self.client.ended.append((self.kwargs, kwargs))


class FakeClient:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list = []
        self.ended: list = []
        self.flush_count = 0
        self.fail = fail

    def trace(self, **kwargs):
        if self.fail:
            raise RuntimeError("upstream unavailable")
        self.calls.append(kwargs)
        return FakeTrace(self, kwargs)

    def flush(self, timeout=None) -> bool:
        self.flush_count += 1
        return not self.fail


def _event() -> Event:
    return Event(
        event_id="event-1",
        experiment_id="exp-1",
        kind="trial_finished",
        payload={
            "api_key": "do-not-send",
            "nested": {"password": "also-secret", "ok": 1},
        },
    )


def test_opik_maps_event_redacts_and_deduplicates() -> None:
    client = FakeClient()
    sink = OpikEventSink(client=client, project_name="test-project")

    assert sink.append(_event()) is True
    assert sink.append(_event()) is False

    assert len(client.calls) == 1
    call = client.calls[0]
    assert UUID(call["id"]).version == 7
    assert call["metadata"]["event_id"] == "event-1"
    assert call["name"] == "trial_finished"
    assert call["project_name"] == "test-project"
    assert call["input"]["payload"]["api_key"] == "[REDACTED]"
    assert call["input"]["payload"]["nested"]["password"] == "[REDACTED]"
    assert client.flush_count == 1


def test_opik_upstream_failure_is_explicit_and_retryable() -> None:
    client = FakeClient(fail=True)
    sink = OpikEventSink(client=client)

    with pytest.raises(TelemetryError):
        sink.append(_event())

    client.fail = False
    assert sink.append(_event()) is True
    assert len(client.calls) == 1
