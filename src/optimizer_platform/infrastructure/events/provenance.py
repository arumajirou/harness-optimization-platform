"""Event-backed provenance persistence without raw call payloads."""

from __future__ import annotations

from optimizer_platform.contracts.events import Event
from optimizer_platform.contracts.ports import EventStore, ProvenanceStore
from optimizer_platform.contracts.provenance import CallRecord


class EventProvenanceStore(ProvenanceStore):
    def __init__(self, events: EventStore) -> None:
        self._events = events

    def append(self, record: CallRecord) -> None:
        self._events.append(
            Event(
                experiment_id=record.experiment_id,
                kind="call_provenance",
                payload=record.to_payload(),
            )
        )
