"""Generic, safe CLI-to-Optimizer anti-corruption layer.

The command is operator-supplied and executed without a shell.  This module does
not claim that a real upstream CLI has been installed or verified; tests use a
local Python fake CLI.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from optimizer_platform.contracts.candidate import (
    PROTECTED_FIELDS,
    CandidateProposal,
    CandidateVersion,
)
from optimizer_platform.contracts.capabilities import (
    CAP_CONFIG_EXPORT,
    CAP_COST_REPORTING,
    AdapterCapabilities,
    UnsupportedCapability,
)
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.execution import COST_CATEGORIES, CostBreakdown


class CliAdapterError(RuntimeError):
    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


class CliOptimizerAdapter:
    """Invoke an upstream CLI without shell interpolation or hidden test data."""

    def __init__(
        self,
        *,
        adapter_id: str,
        command: tuple[str, ...] | list[str],
        workspace_root: str | Path,
        timeout_seconds: float = 30.0,
        max_attempts: int = 1,
    ) -> None:
        if (
            not isinstance(adapter_id, str)
            or not adapter_id
            or isinstance(command, (str, bytes))
            or not command
            or any(not isinstance(part, str) or not part for part in command)
        ):
            raise ValueError("adapter_id and a non-empty argv command are required")
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or timeout_seconds <= 0
        ):
            raise ValueError("timeout_seconds must be positive")
        if (
            isinstance(max_attempts, bool)
            or not isinstance(max_attempts, int)
            or max_attempts < 1
        ):
            raise ValueError("max_attempts must be positive")
        self._adapter_id = adapter_id
        self._command = tuple(command)
        self._workspace_root = Path(workspace_root)
        self._timeout = float(timeout_seconds)
        self._max_attempts = max_attempts
        self._last_proposal: CandidateProposal | None = None
        self._last_parent: CandidateVersion | None = None
        self.reports: list[EvaluationReport] = []

    def name(self) -> str:
        return self._adapter_id

    def capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities(frozenset({CAP_CONFIG_EXPORT, CAP_COST_REPORTING}))

    def editable_fields(self) -> tuple[str, ...]:
        if self._last_proposal is None:
            return ()
        return self._last_proposal.changed_fields

    @staticmethod
    def _cost(value: Any) -> CostBreakdown | None:
        if value is None:
            return None
        if not isinstance(value, Mapping) or set(value) != set(COST_CATEGORIES):
            raise CliAdapterError("upstream cost_breakdown must cover every category")
        try:
            return CostBreakdown(**dict(value))
        except (TypeError, ValueError) as exc:
            raise CliAdapterError("invalid upstream cost_breakdown") from exc

    def _map_proposal(
        self, payload: Any, parent: CandidateVersion
    ) -> CandidateProposal:
        if not isinstance(payload, Mapping):
            raise CliAdapterError("upstream proposal must be a JSON object")
        required = {"parent_hash", "changed_fields", "config_diff"}
        if not required <= set(payload):
            raise CliAdapterError("upstream proposal is missing required fields")
        if payload["parent_hash"] != parent.hash:
            raise CliAdapterError("upstream proposal parent hash mismatch")
        changed_fields = payload["changed_fields"]
        config_diff = payload["config_diff"]
        if (
            not isinstance(changed_fields, (list, tuple))
            or any(not isinstance(field, str) or not field for field in changed_fields)
            or not isinstance(config_diff, Mapping)
        ):
            raise CliAdapterError("invalid upstream proposal fields")
        try:
            proposal = CandidateProposal(
                optimizer_source=self._adapter_id,
                parent_hash=parent.hash,
                changed_fields=tuple(changed_fields),
                config_diff=config_diff,
                required_capabilities=frozenset(
                    payload.get("required_capabilities", [])
                ),
                cost_breakdown=self._cost(payload.get("cost_breakdown")),
            )
        except (TypeError, ValueError) as exc:
            raise CliAdapterError(f"invalid upstream proposal: {exc}") from exc
        try:
            proposal.require_capabilities(self.capabilities())
        except UnsupportedCapability as exc:
            raise UnsupportedCapability(
                f"upstream requires unsupported capability: {exc}"
            ) from exc
        return proposal

    def ask(
        self, parent: CandidateVersion, context: dict[str, Any]
    ) -> CandidateProposal:
        if not isinstance(context, dict):
            raise TypeError("context must be a dict")
        exposed = PROTECTED_FIELDS & set(context)
        if exposed or context.get("split") == "test":
            raise ValueError(
                f"optimizer context contains protected evidence: {sorted(exposed)}"
            )
        self._workspace_root.mkdir(parents=True, exist_ok=True)
        workspace = Path(
            tempfile.mkdtemp(prefix=f"{self._adapter_id}-", dir=self._workspace_root)
        )
        request = json.dumps(
            {
                "parent_hash": parent.hash,
                "config": parent.to_payload(),
                "context": context,
            },
            separators=(",", ":"),
        ).encode()
        for attempt in range(self._max_attempts):
            try:
                completed = subprocess.run(
                    self._command,
                    input=request,
                    cwd=workspace,
                    env={
                        "PATH": os.environ.get("PATH", ""),
                        "PYTHONHASHSEED": "0",
                        "LANG": "C.UTF-8",
                    },
                    capture_output=True,
                    timeout=self._timeout,
                    check=False,
                    shell=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise CliAdapterError(
                    "upstream CLI timeout; result is unknown", retryable=False
                ) from exc
            except OSError as exc:
                if attempt + 1 < self._max_attempts:
                    continue
                raise CliAdapterError(
                    "upstream CLI could not start", retryable=True
                ) from exc
            if completed.returncode != 0:
                raise CliAdapterError(
                    f"upstream CLI exited {completed.returncode}; output is not trusted",
                    retryable=False,
                )
            try:
                payload = json.loads(completed.stdout)
            except (ValueError, UnicodeDecodeError) as exc:
                raise CliAdapterError(
                    "upstream CLI returned malformed JSON", retryable=False
                ) from exc
            proposal = self._map_proposal(payload, parent)
            self._last_proposal = proposal
            self._last_parent = parent
            return proposal
        raise AssertionError("unreachable")

    def tell(self, proposal: CandidateProposal, report: EvaluationReport) -> None:
        if proposal is not self._last_proposal:
            raise ValueError("proposal was not created by this optimizer")
        self.reports.append(report)

    def export_config(self) -> dict[str, Any]:
        if self._last_proposal is None or self._last_parent is None:
            return {}
        config = self._last_parent.to_payload()
        config.update(self._last_proposal.to_payload())
        return {"adapter_id": self._adapter_id, "config": config}
