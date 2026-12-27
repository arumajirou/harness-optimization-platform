import hashlib
import importlib
import json

from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore


def _record(module):
    return module.CallRecord(
        experiment_id="experiment-1",
        execution_id="execution-1",
        kind="model",
        adapter="fake",
        target_ref="model-a",
        input_sha256=hashlib.sha256(b"secret prompt").hexdigest(),
        output_sha256=hashlib.sha256(b"secret output").hexdigest(),
    )


def test_event_provenance_persists_hashes_without_raw_call_payloads(tmp_path):
    provenance = importlib.import_module("optimizer_platform.contracts.provenance")
    events_module = importlib.import_module("optimizer_platform.infrastructure.events.provenance")
    store = SqliteStore(tmp_path / "provenance.sqlite")
    record = _record(provenance)

    events_module.EventProvenanceStore(store).append(record)

    events = store.list_events("experiment-1")
    assert len(events) == 1
    assert events[0]["kind"] == "call_provenance"
    payload = events[0]["payload"]
    assert payload["input_sha256"] == record.input_sha256
    assert payload["output_sha256"] == record.output_sha256
    assert "secret prompt" not in json.dumps(payload)
    assert "secret output" not in json.dumps(payload)
    store.close()


def test_event_provenance_store_satisfies_the_boundary_port(tmp_path):
    provenance = importlib.import_module("optimizer_platform.contracts.provenance")
    events_module = importlib.import_module("optimizer_platform.infrastructure.events.provenance")
    ports = importlib.import_module("optimizer_platform.contracts.ports")
    store = SqliteStore(tmp_path / "provenance-port.sqlite")
    adapter = events_module.EventProvenanceStore(store)

    assert isinstance(ports.ProvenanceStore, type)
    assert isinstance(adapter, ports.ProvenanceStore)
    adapter.append(_record(provenance))
    store.close()
