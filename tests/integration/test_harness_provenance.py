from __future__ import annotations

import json
import re
import sys

from optimizer_platform.contracts.execution import ExecutionRequest
from optimizer_platform.infrastructure.events.provenance import EventProvenanceStore
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore
from optimizer_platform.integrations.fakes import FakeModelBackend
from optimizer_platform.integrations.models.model_runner import ModelBackendRunner
from optimizer_platform.integrations.sandboxes.local import LocalSandboxRunner


def _request(command: tuple[str, ...], config: dict) -> ExecutionRequest:
    return ExecutionRequest(
        config_hash="c" * 64,
        task_revision="r1",
        environment_revision="env-1",
        idempotency_key="execution-1",
        config=config,
        task={
            "task_id": "t1",
            "revision": "r1",
            "split": "validation",
            "input": "secret prompt",
            "command": command,
            "verifier_ref": "score",
            "environment_digest": "env-1",
        },
    )


def test_model_provenance_persists_hashes_without_raw_prompt_or_credentials(
    tmp_path,
) -> None:
    from optimizer_platform.integrations.harnesses.provenance import (
        ProvenanceRecordingRunner,
    )

    store = SqliteStore(tmp_path / "model.sqlite")
    backend = FakeModelBackend(response_text="model secret output", cost_micro_usd=0)
    runner = ProvenanceRecordingRunner(
        ModelBackendRunner(backend, workspace_root=tmp_path / "workspaces"),
        provenance=EventProvenanceStore(store),
        experiment_id="experiment-1",
        kind="model",
        adapter="fake-model",
    )

    result = runner.run(
        _request((), {"model_ref": "fake-model", "api_key": "config-secret"})
    )

    assert result.terminal_status == "SUCCEEDED"
    events = store.list_events("experiment-1")
    assert len(events) == 1
    payload = events[0]["payload"]
    assert payload["kind"] == "model"
    assert re.fullmatch(r"[0-9a-f]{64}", payload["input_sha256"])
    assert re.fullmatch(r"[0-9a-f]{64}", payload["output_sha256"])
    serialized = json.dumps(events)
    assert "secret prompt" not in serialized
    assert "model secret output" not in serialized
    assert "config-secret" not in serialized
    store.close()


def test_tool_provenance_persists_hash_only_call_record(tmp_path) -> None:
    from optimizer_platform.integrations.harnesses.provenance import (
        ProvenanceRecordingRunner,
    )

    command: tuple[str, ...] = (sys.executable, "-c", "print('token=secret-value')")
    store = SqliteStore(tmp_path / "tool.sqlite")
    runner = ProvenanceRecordingRunner(
        LocalSandboxRunner(tmp_path / "workspaces", allowed_commands={command}),
        provenance=EventProvenanceStore(store),
        experiment_id="experiment-1",
        kind="tool",
        adapter="local-sandbox",
    )

    result = runner.run(_request(command, {"security_controls": ["secret_redaction"]}))

    assert "secret-value" not in result.output["stdout"]
    events = store.list_events("experiment-1")
    assert len(events) == 1
    assert events[0]["payload"]["kind"] == "tool"
    serialized = json.dumps(events)
    assert "secret prompt" not in serialized
    assert "secret-value" not in serialized
    store.close()
