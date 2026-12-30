"""HarnessRunner adapter that executes a task through a ModelBackend.

The backend is injected.  Tests use :class:`FakeModelBackend`; constructing this
adapter does not enable a network connection or a model download.
"""

from __future__ import annotations

import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from optimizer_platform.contracts.capabilities import (
    CAP_COST_REPORTING,
    AdapterCapabilities,
    UnsupportedCapability,
)
from optimizer_platform.contracts.execution import (
    NOT_APPLICABLE,
    CostBreakdown,
    ExecutionNotStarted,
    ExecutionRequest,
    ExecutionResult,
)
from optimizer_platform.contracts.harness import validate_harness_config
from optimizer_platform.contracts.ports import ModelBackend, ModelResponse
from optimizer_platform.integrations.models.openai_compatible import ModelBackendError
from optimizer_platform.integrations.sandboxes.local import _safe_config, _safe_text


class ModelBackendRunner:
    """Adapt a ModelBackend to the common executable-task contract."""

    def __init__(self, backend: ModelBackend, *, workspace_root: str | Path) -> None:
        backend.capabilities().require(frozenset({CAP_COST_REPORTING}))
        self._backend = backend
        self.workspace_root = Path(workspace_root)

    def capabilities(self) -> AdapterCapabilities:
        return self._backend.capabilities()

    def prepare(self) -> None:
        """The injected backend is prepared by its owner."""

    @staticmethod
    def _validate_config(config: Mapping[str, Any]) -> None:
        validate_harness_config(config)
        profile = config.get("workspace_profile", "local")
        if profile != "local":
            raise UnsupportedCapability(f"workspace profile is not verified: {profile}")
        if config.get("execution_mode", "sequential") != "sequential":
            raise UnsupportedCapability("only sequential execution is verified")
        if config.get("agent_count", 1) != 1:
            raise UnsupportedCapability(
                "multiple agents require a verified multi-agent executor"
            )
        for surface in (
            "supervisor_worker",
            "planning",
            "memory_policy",
            "skill_policy",
        ):
            value = config.get(surface)
            if isinstance(value, Mapping) and value.get("enabled", False):
                raise UnsupportedCapability(
                    f"{surface} requires an unsupported executor capability"
                )
        controls = config.get("security_controls", [])
        if not isinstance(controls, (list, tuple)):
            raise UnsupportedCapability("security_controls must be a list")
        allowed_controls = {
            "secret_redaction",
            "command_allowlist",
            "workspace_isolation",
        }
        if any(control not in allowed_controls for control in controls):
            raise UnsupportedCapability(
                "unsupported or weakening security control requested"
            )
        diff = config.get("diff_policy")
        if isinstance(diff, Mapping) and (
            diff.get("auto_fix", False) or diff.get("revert_on_failure", False)
        ):
            raise UnsupportedCapability(
                "automatic diff correction/revert is not verified"
            )

    @staticmethod
    def _cost(response: ModelResponse) -> CostBreakdown:
        cost = response.cost_micro_usd
        if cost is None:
            return CostBreakdown()
        if isinstance(cost, bool) or not isinstance(cost, int) or cost < 0:
            raise ModelBackendError("model returned invalid cost_micro_usd")
        return CostBreakdown(
            target_agent=cost,
            candidate_generation=NOT_APPLICABLE,
            reflection=NOT_APPLICABLE,
            judge=NOT_APPLICABLE,
            retries=NOT_APPLICABLE,
            local_compute=NOT_APPLICABLE,
        )

    def run(self, request: ExecutionRequest) -> ExecutionResult:
        if not isinstance(request.task, Mapping) or not isinstance(
            request.config, Mapping
        ):
            raise ValueError("model runner requires request.task and request.config")  # noqa: TRY004
        self._validate_config(request.config)
        prompt = request.task.get("prompt", request.task.get("input"))
        if not isinstance(prompt, str):
            raise ValueError("model task requires a string prompt or input")  # noqa: TRY004
        model_ref = request.config.get("model_ref")
        if not isinstance(model_ref, str) or not model_ref:
            raise ValueError("model task requires config.model_ref")

        try:
            response = self._backend.generate(prompt, model_ref)
        except ModelBackendError as exc:
            # Only a backend explicitly marked as not-started is safe to resume
            # through the execution-intent boundary. Uncertain failures remain
            # failures and must not be blindly retried.
            if exc.retryable:
                raise ExecutionNotStarted(str(exc)) from exc
            raise
        safe_response = _safe_text(response.text)
        self.workspace_root.mkdir(parents=True, exist_ok=True)
        workspace = Path(
            tempfile.mkdtemp(
                prefix=f"{request.task.get('task_id', 'task')}-",
                dir=self.workspace_root,
            )
        )
        (workspace / "response.txt").write_text(safe_response, encoding="utf-8")
        output: dict[str, Any] = {
            "schema_version": 1,
            "task": {
                key: _safe_text(str(value))
                for key, value in request.task.items()
                if key not in {"input", "prompt", "command"}
            },
            "workspace": str(workspace),
            "response": safe_response,
            "model_ref": _safe_text(response.model_ref),
            "usage": response.usage,
            "cost_basis": response.cost_basis,
            "request_id": response.request_id,
            "applied_surfaces": sorted(request.config),
        }
        cost = self._cost(response)
        return ExecutionResult(
            config_hash=request.config_hash,
            task_revision=request.task_revision,
            environment_revision=request.environment_revision,
            terminal_status="SUCCEEDED",
            evidence_refs=(request.idempotency_key,) if request.idempotency_key else (),
            cost_breakdown=cost,
            output=output,
            idempotency_key=request.idempotency_key,
            reservation_id=request.reservation_id,
            billing_state="REPORTED"
            if response.cost_micro_usd is not None
            else "UNKNOWN",
            verifier_revision=request.verifier_revision,
            config=_safe_config(request.config),
        )
