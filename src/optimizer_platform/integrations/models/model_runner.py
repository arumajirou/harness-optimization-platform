"""HarnessRunner adapter that executes a task through a ModelBackend."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any, Mapping

from optimizer_platform.contracts.capabilities import CAP_COST_REPORTING, AdapterCapabilities
from optimizer_platform.contracts.harness import validate_harness_config
from optimizer_platform.contracts.execution import (
    NOT_APPLICABLE,
    CostBreakdown,
    ExecutionNotStarted,
    ExecutionRequest,
    ExecutionResult,
)
from optimizer_platform.contracts.ports import ModelBackend, ModelResponse
from optimizer_platform.integrations.models.openai_compatible import ModelBackendError


class ModelBackendRunner:
    def __init__(self, backend: ModelBackend, *, workspace_root: str | Path) -> None:
        backend.capabilities().require(frozenset({CAP_COST_REPORTING}))
        self._backend = backend
        self.workspace_root = Path(workspace_root)
        self.workspace_root.mkdir(parents=True, exist_ok=True)

    def capabilities(self) -> AdapterCapabilities:
        return self._backend.capabilities()

    def prepare(self) -> None:
        return None

    @staticmethod
    def _cost(response: ModelResponse) -> CostBreakdown:
        if response.cost_micro_usd is None:
            return CostBreakdown()
        if (
            isinstance(response.cost_micro_usd, bool)
            or not isinstance(response.cost_micro_usd, int)
            or response.cost_micro_usd < 0
        ):
            raise ModelBackendError("model returned invalid cost_micro_usd")
        return CostBreakdown(
            target_agent=response.cost_micro_usd,
            candidate_generation=NOT_APPLICABLE,
            reflection=NOT_APPLICABLE,
            judge=NOT_APPLICABLE,
            retries=NOT_APPLICABLE,
            local_compute=NOT_APPLICABLE,
        )

    def run(self, request: ExecutionRequest) -> ExecutionResult:
        if not isinstance(request.task, Mapping) or not isinstance(request.config, Mapping):
            raise ValueError("model runner requires request.task and request.config")
        validate_harness_config(request.config)
        prompt = request.task.get("prompt", request.task.get("input"))
        if not isinstance(prompt, str):
            raise ValueError("model task requires a string prompt or input")
        model_ref = request.config.get("model_ref")
        if not isinstance(model_ref, str) or not model_ref:
            raise ValueError("model task requires config.model_ref")
        try:
            response = self._backend.generate(prompt, model_ref)
        except ModelBackendError as exc:
            if exc.retryable:
                raise ExecutionNotStarted(str(exc)) from exc
            raise
        workspace = Path(tempfile.mkdtemp(prefix=f"{request.task.get('task_id', 'task')}-", dir=self.workspace_root))
        (workspace / "response.txt").write_text(response.text, encoding="utf-8")
        output: dict[str, Any] = {
            "schema_version": 1,
            "task": {
                key: value
                for key, value in request.task.items()
                if key not in {"input", "prompt", "command"}
            },
            "workspace": str(workspace),
            "response": response.text,
            "usage": response.usage,
            "cost_basis": response.cost_basis,
            "applied_surfaces": sorted(request.config),
        }
        cost = self._cost(response)
        return ExecutionResult(
            config_hash=request.config_hash,
            task_revision=request.task_revision,
            environment_revision=request.environment_revision,
            terminal_status="SUCCEEDED",
            evidence_refs=(request.idempotency_key,),
            cost_breakdown=cost,
            output=output,
            idempotency_key=request.idempotency_key,
            reservation_id=request.reservation_id,
            billing_state="REPORTED" if response.cost_micro_usd is not None else "UNKNOWN",
            verifier_revision=request.verifier_revision,
            config=dict(request.config),
        )
