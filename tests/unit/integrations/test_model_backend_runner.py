from __future__ import annotations

import pytest
from pathlib import Path

from optimizer_platform.contracts.capabilities import CAP_COST_REPORTING, AdapterCapabilities
from optimizer_platform.contracts.execution import ExecutionNotStarted, ExecutionRequest
from optimizer_platform.contracts.ports import ModelResponse
from optimizer_platform.integrations.models.openai_compatible import ModelBackendError
from optimizer_platform.integrations.models.model_runner import ModelBackendRunner


class FakeBackend:
    def __init__(self, response: ModelResponse | None = None, error: Exception | None = None) -> None:
        self.response = response
        self.error = error
        self.calls = []

    def capabilities(self):
        return AdapterCapabilities(frozenset({CAP_COST_REPORTING}))

    def generate(self, prompt: str, model_ref: str):
        self.calls.append((prompt, model_ref))
        if self.error:
            raise self.error
        return self.response


def _request() -> ExecutionRequest:
    return ExecutionRequest(
        config_hash="c" * 64,
        task_revision="r1",
        environment_revision="env-1",
        idempotency_key="key-1",
        reservation_id="reservation-1",
        config={"model_ref": "model-a"},
        task={
            "task_id": "t1",
            "revision": "r1",
            "split": "validation",
            "input": "hello",
            "verifier_ref": "score",
            "environment_digest": "env-1",
        },
        verifier_revision="verifier-1",
    )


def test_model_backend_runner_persists_response_usage_and_cost(tmp_path) -> None:
    backend = FakeBackend(
        ModelResponse(
            text="expected",
            model_ref="model-a",
            cost_micro_usd=125,
            usage={"total_tokens": 3},
            cost_basis="provider_reported_cost",
        )
    )
    runner = ModelBackendRunner(backend, workspace_root=tmp_path)

    result = runner.run(_request())

    assert backend.calls == [("hello", "model-a")]
    assert result.terminal_status == "SUCCEEDED"
    assert result.output["response"] == "expected"
    assert result.output["usage"]["total_tokens"] == 3
    assert result.output["cost_basis"] == "provider_reported_cost"
    assert result.cost_micro_usd == 125
    assert Path(result.output["workspace"], "response.txt").read_text() == "expected"


def test_model_backend_runner_keeps_unknown_cost_unknown(tmp_path) -> None:
    backend = FakeBackend(ModelResponse(text="expected", model_ref="model-a"))
    runner = ModelBackendRunner(backend, workspace_root=tmp_path)

    result = runner.run(_request())

    assert result.cost_micro_usd is None
    assert result.billing_state == "UNKNOWN"
    assert result.requires_reconciliation


def test_model_backend_runner_distinguishes_start_failure_from_uncertain_failure(tmp_path) -> None:
    backend = FakeBackend(error=ModelBackendError("refused", retryable=True))
    runner = ModelBackendRunner(backend, workspace_root=tmp_path)
    with pytest.raises(ExecutionNotStarted):
        runner.run(_request())

    backend = FakeBackend(error=ModelBackendError("timeout"))
    runner = ModelBackendRunner(backend, workspace_root=tmp_path)
    with pytest.raises(ModelBackendError):
        runner.run(_request())
