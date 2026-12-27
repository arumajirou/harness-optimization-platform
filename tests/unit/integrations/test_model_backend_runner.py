from __future__ import annotations

from pathlib import Path

from optimizer_platform.contracts.capabilities import UnsupportedCapability
from optimizer_platform.contracts.execution import ExecutionRequest, ExecutionResult
from optimizer_platform.integrations.fakes import FakeModelBackend
from optimizer_platform.integrations.models.model_runner import ModelBackendRunner


def _request(config: dict | None = None) -> ExecutionRequest:
    return ExecutionRequest(
        config_hash="c" * 64,
        task_revision="r1",
        environment_revision="env-1",
        idempotency_key="key-1",
        reservation_id="reservation-1",
        verifier_revision="verifier-1",
        config=config or {"model_ref": "fake-model"},
        task={
            "task_id": "t1",
            "revision": "r1",
            "split": "validation",
            "input": "hello",
            "verifier_ref": "score",
            "environment_digest": "env-1",
        },
    )


def test_model_backend_runner_preserves_execution_identity_and_cost(tmp_path) -> None:
    backend = FakeModelBackend(response_text="fake response", cost_micro_usd=125)
    runner = ModelBackendRunner(backend, workspace_root=tmp_path / "workspaces")

    result = runner.run(_request())

    assert isinstance(result, ExecutionResult)
    assert backend.calls == [("hello", "fake-model")]
    assert result.config_hash == "c" * 64
    assert result.task_revision == "r1"
    assert result.environment_revision == "env-1"
    assert result.idempotency_key == "key-1"
    assert result.reservation_id == "reservation-1"
    assert result.verifier_revision == "verifier-1"
    assert result.terminal_status == "SUCCEEDED"
    assert result.cost_breakdown.target_agent == 125
    assert result.cost_breakdown.total() == 125
    assert result.output["response"] == "fake response"
    assert (Path(result.output["workspace"]) / "response.txt").read_text() == "fake response"


def test_model_backend_runner_keeps_unknown_cost_unknown(tmp_path) -> None:
    runner = ModelBackendRunner(
        FakeModelBackend(response_text="ok", cost_micro_usd=None),
        workspace_root=tmp_path,
    )

    result = runner.run(_request())

    assert result.cost_micro_usd is None
    assert result.billing_state == "UNKNOWN"
    assert result.requires_reconciliation


def test_model_backend_runner_rejects_unverified_profile_before_call(tmp_path) -> None:
    backend = FakeModelBackend()
    runner = ModelBackendRunner(backend, workspace_root=tmp_path / "workspaces")

    try:
        runner.run(_request({"model_ref": "fake-model", "workspace_profile": "docker"}))
    except UnsupportedCapability:
        pass
    else:
        raise AssertionError("docker profile must be rejected")

    assert backend.calls == []
    assert not (tmp_path / "workspaces").exists()


def test_model_backend_runner_does_not_persist_credential_values(tmp_path) -> None:
    runner = ModelBackendRunner(
        FakeModelBackend(response_text="ok", cost_micro_usd=0),
        workspace_root=tmp_path,
    )

    result = runner.run(_request({"model_ref": "fake-model", "api_key": "config-secret"}))

    assert "config-secret" not in str(result.config)
    assert result.config["api_key"] == "[REDACTED]"
