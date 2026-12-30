from __future__ import annotations

from pathlib import Path

import pytest

from optimizer_platform.contracts.capabilities import (
    CAP_COST_REPORTING,
    AdapterCapabilities,
    UnsupportedCapability,
)
from optimizer_platform.contracts.execution import (
    COST_CATEGORIES,
    ExecutionNotStarted,
    ExecutionRequest,
    ExecutionResult,
)
from optimizer_platform.contracts.ports import ModelResponse
from optimizer_platform.integrations.fakes import FakeModelBackend
from optimizer_platform.integrations.models.model_runner import ModelBackendRunner
from optimizer_platform.integrations.models.openai_compatible import ModelBackendError


class ContractFakeBackend:
    def __init__(
        self, response: ModelResponse | None = None, error: Exception | None = None
    ) -> None:
        self.response = response
        self.error = error
        self.calls: list = []

    def capabilities(self):
        return AdapterCapabilities(frozenset({CAP_COST_REPORTING}))

    def generate(self, prompt: str, model_ref: str):
        self.calls.append((prompt, model_ref))
        if self.error:
            raise self.error
        return self.response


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
    assert (
        Path(result.output["workspace"]) / "response.txt"
    ).read_text() == "fake response"


def test_model_backend_runner_keeps_unknown_cost_unknown(tmp_path) -> None:
    runner = ModelBackendRunner(
        FakeModelBackend(response_text="ok", cost_micro_usd=None),
        workspace_root=tmp_path,
    )

    result = runner.run(_request())

    assert result.cost_micro_usd is None
    assert result.billing_state == "UNKNOWN"
    assert result.requires_reconciliation
    assert result.cost_breakdown.unknown_categories == COST_CATEGORIES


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

    result = runner.run(
        _request({"model_ref": "fake-model", "api_key": "config-secret"})
    )

    assert "config-secret" not in str(result.config)
    assert result.config is not None
    assert result.config["api_key"] == "[REDACTED]"


def test_model_backend_runner_persists_response_usage_and_cost(tmp_path) -> None:
    backend = ContractFakeBackend(
        ModelResponse(
            text="expected",
            model_ref="model-a",
            cost_micro_usd=125,
            usage={"total_tokens": 3},
            cost_basis="provider_reported_cost",
        )
    )
    runner = ModelBackendRunner(backend, workspace_root=tmp_path)

    result = runner.run(_request({"model_ref": "model-a"}))

    assert backend.calls == [("hello", "model-a")]
    assert result.terminal_status == "SUCCEEDED"
    assert result.output["response"] == "expected"
    assert result.output["usage"]["total_tokens"] == 3
    assert result.output["cost_basis"] == "provider_reported_cost"
    assert result.cost_micro_usd == 125
    assert Path(result.output["workspace"], "response.txt").read_text() == "expected"


def test_model_backend_runner_rejects_invalid_cost_as_backend_error(tmp_path) -> None:
    backend = ContractFakeBackend(
        ModelResponse(text="expected", model_ref="model-a", cost_micro_usd=-1)
    )
    runner = ModelBackendRunner(backend, workspace_root=tmp_path)
    with pytest.raises(ModelBackendError):
        runner.run(_request({"model_ref": "model-a"}))


def test_model_backend_runner_distinguishes_start_failure_from_uncertain_failure(
    tmp_path,
) -> None:
    backend = ContractFakeBackend(error=ModelBackendError("refused", retryable=True))
    runner = ModelBackendRunner(backend, workspace_root=tmp_path)
    with pytest.raises(ExecutionNotStarted):
        runner.run(_request())

    backend = ContractFakeBackend(error=ModelBackendError("timeout"))
    runner = ModelBackendRunner(backend, workspace_root=tmp_path)
    with pytest.raises(ModelBackendError):
        runner.run(_request())
