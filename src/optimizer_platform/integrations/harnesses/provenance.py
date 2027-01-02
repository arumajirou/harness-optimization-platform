"""Hash-only provenance decorator for HarnessRunner adapters."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from optimizer_platform.contracts.capabilities import AdapterCapabilities
from optimizer_platform.contracts.execution import ExecutionRequest, ExecutionResult
from optimizer_platform.contracts.ports import HarnessRunner, ProvenanceStore
from optimizer_platform.contracts.provenance import CallRecord


def _json_default(value: Any) -> Any:
    if hasattr(value, "items"):
        return dict(value)
    if hasattr(value, "__dataclass_fields__"):
        return {name: getattr(value, name) for name in value.__dataclass_fields__}
    if isinstance(value, (tuple, list)):
        return list(value)
    return str(value)


def _digest(value: Any) -> str:
    blob = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=_json_default,
    ).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


class ProvenanceRecordingRunner:
    """Delegate execution and persist only call identity hashes."""

    def __init__(
        self,
        runner: HarnessRunner,
        *,
        provenance: ProvenanceStore,
        experiment_id: str,
        kind: str,
        adapter: str | None = None,
    ) -> None:
        if kind not in {"model", "tool"}:
            raise ValueError("provenance kind must be model or tool")
        if not experiment_id:
            raise ValueError("experiment_id is required for provenance")
        self._runner = runner
        self._provenance = provenance
        self._experiment_id = experiment_id
        self._kind = kind
        self._adapter = adapter or type(runner).__name__

    def capabilities(self) -> AdapterCapabilities:
        return self._runner.capabilities()

    def prepare(self) -> None:
        prepare = getattr(self._runner, "prepare", None)
        if callable(prepare):
            prepare()

    def _target_ref(self, request: ExecutionRequest, result: ExecutionResult) -> str:
        if self._kind == "model" and isinstance(request.config, Mapping):
            value = request.config.get("model_ref")
            if isinstance(value, str) and value:
                return value
        if isinstance(result.output, Mapping):
            value = result.output.get("selected_tool")
            if isinstance(value, str) and value:
                return value
        if isinstance(request.task, Mapping):
            command = request.task.get("command")
            if (
                isinstance(command, (list, tuple))
                and command
                and isinstance(command[0], str)
            ):
                return command[0]
        return "unknown"

    def run(self, request: ExecutionRequest) -> ExecutionResult:
        if not request.idempotency_key:
            raise ValueError("provenance requires an execution idempotency key")
        result = self._runner.run(request)
        input_identity = {
            "config": request.config,
            "task": request.task,
        }
        output_identity = {
            "output": result.output,
            "cost_breakdown": result.cost_breakdown,
        }
        self._provenance.append(
            CallRecord(
                experiment_id=self._experiment_id,
                execution_id=request.idempotency_key,
                kind=self._kind,
                adapter=self._adapter,
                target_ref=self._target_ref(request, result),
                input_sha256=_digest(input_identity),
                output_sha256=_digest(output_identity),
            )
        )
        return result
