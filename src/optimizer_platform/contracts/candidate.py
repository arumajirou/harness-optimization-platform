"""Candidate identity and optimizer proposal contracts.

A candidate's identity is the SHA-256 hash of its complete, canonical JSON
configuration.  Configurations are recursively immutable after construction;
callers can use :meth:`CandidateVersion.to_payload` when a mutable DTO is needed.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from optimizer_platform.contracts.capabilities import AdapterCapabilities
from optimizer_platform.contracts.execution import CostBreakdown
from optimizer_platform.contracts.harness import validate_harness_config

PROTECTED_FIELDS = frozenset(
    {
        "evaluator_revision",
        "quality_floor",
        "tolerance",
        "min_samples",
        "hidden_tests",
        "test_split",
        "budget_limit",
        "verification_policy",
        "security_policy",
        "mandatory_verifiers",
        "permission_ceiling",
        "secret_policy",
        "evaluation_policy",
        "operator_policy",
    }
)

ALLOWED_SEARCH_FIELDS = frozenset(
    {
        "model_ref",
        "prompt_ref",
        "reasoning_policy",
        "retry_policy",
        "context_policy",
        "tool_allowlist",
        "task_decomposition",
        "supervisor_worker",
        "planning",
        "tool_policy",
        "verification_order",
        "additional_verifiers",
        "stop_policy",
        "memory_policy",
        "agent_count",
        "execution_mode",
        "workspace_profile",
        "diff_policy",
        "skill_policy",
        "audit_policy",
        "security_controls",
    }
)


class ProposalRejected(Exception):
    """An optimizer proposal violates the operator-controlled search space."""


def _json_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError("candidate configuration keys must be strings")
            result[key] = _json_value(item)
        return result
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("candidate configuration contains a non-finite number")
    return value


def canonical_hash(payload: Mapping[str, Any]) -> str:
    """Return a stable hash of the complete configuration."""

    blob = json.dumps(
        _json_value(payload),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    return value


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw(item) for item in value]
    return value


@dataclass(frozen=True)
class CandidateProposal:
    """A proposal from an optimizer, including its required adapter capabilities."""

    optimizer_source: str
    parent_hash: str
    changed_fields: tuple[str, ...]
    config_diff: Mapping[str, Any]
    required_capabilities: frozenset[str] = field(default_factory=frozenset)
    # Declared coverage for costs required by the proposal.  None means that
    # the optimizer did not declare coverage; CostBreakdown() means unknown.
    cost_breakdown: CostBreakdown | None = None

    def __post_init__(self) -> None:
        if not self.optimizer_source:
            raise ProposalRejected("optimizer_source is required")
        if not self.parent_hash:
            raise ProposalRejected("parent_hash is required")
        if len(set(self.changed_fields)) != len(self.changed_fields):
            raise ProposalRejected("changed_fields must not contain duplicates")
        protected = set(self.changed_fields) & PROTECTED_FIELDS
        if protected:
            raise ProposalRejected(
                f"proposal touches protected fields: {sorted(protected)}"
            )
        outside = set(self.changed_fields) - ALLOWED_SEARCH_FIELDS
        if outside:
            raise ProposalRejected(
                f"proposal touches non-searchable fields: {sorted(outside)}"
            )
        if set(self.config_diff) != set(self.changed_fields):
            raise ProposalRejected("config_diff keys must match changed_fields")
        validation_diff = dict(self.config_diff)
        if self.optimizer_source == "optuna":
            # Optuna's generic contract accepts compact numeric search-space
            # values. Keep strict mapping validation for structured values.
            for key in ("reasoning_policy", "retry_policy"):
                value = validation_diff.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    if not math.isfinite(value):
                        raise ProposalRejected(f"{key} must be finite")
                    validation_diff.pop(key)
        else:
            # Older non-Optuna optimizers use scalar legacy policy values.
            for key in ("reasoning_policy", "retry_policy", "context_policy"):
                if key in validation_diff and not isinstance(
                    validation_diff[key], Mapping
                ):
                    validation_diff.pop(key)
        try:
            validate_harness_config(validation_diff)
        except ValueError as exc:
            raise ProposalRejected(str(exc)) from exc
        # Validate JSON values and recursively detach the proposal from its caller.
        object.__setattr__(self, "config_diff", _freeze(dict(self.config_diff)))
        _json_value(self.config_diff)
        object.__setattr__(
            self, "required_capabilities", frozenset(self.required_capabilities)
        )
        if self.cost_breakdown is not None and not isinstance(
            self.cost_breakdown, CostBreakdown
        ):
            raise TypeError("cost_breakdown must be a CostBreakdown or None")

    def require_capabilities(self, capabilities: AdapterCapabilities) -> None:
        capabilities.require(self.required_capabilities)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> CandidateProposal:
        """Compatibility constructor for the original field-only proposal API."""

        return cls(
            optimizer_source="legacy",
            parent_hash="0" * 64,
            changed_fields=tuple(data),
            config_diff=dict(data),
        )

    @property
    def fields(self) -> Mapping[str, Any]:
        return self.config_diff

    def to_payload(self) -> dict[str, Any]:
        return _thaw(self.config_diff)


@dataclass(frozen=True)
class CandidateVersion:
    """Immutable candidate version identified by its full configuration hash."""

    content_hash: str | None = None
    parent_hash: str | None = None
    optimizer_source: str = "unknown"
    config: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.config, Mapping):
            raise TypeError("candidate config must be a mapping")
        frozen = _freeze(dict(self.config))
        _json_value(frozen)
        expected_hash = canonical_hash(frozen)
        if self.content_hash is not None and self.content_hash != expected_hash:
            raise ValueError("candidate content_hash does not match complete config")
        object.__setattr__(self, "content_hash", expected_hash)
        object.__setattr__(self, "config", frozen)

    @property
    def hash(self) -> str:
        """Compatibility/readability alias; always the complete config hash."""

        assert self.content_hash is not None
        return self.content_hash

    def to_payload(self) -> dict[str, Any]:
        return _thaw(self.config)

    def with_config(
        self,
        config: Mapping[str, Any],
        *,
        parent_hash: str | None = None,
        optimizer_source: str | None = None,
    ) -> CandidateVersion:
        return CandidateVersion(
            parent_hash=self.hash if parent_hash is None else parent_hash,
            optimizer_source=self.optimizer_source
            if optimizer_source is None
            else optimizer_source,
            config=config,
        )


def export_candidate_config(version: CandidateVersion) -> dict[str, Any]:
    """Export a complete candidate configuration for lossless re-import."""

    return version.to_payload()


def import_candidate_config(
    payload: Mapping[str, Any],
    *,
    expected_hash: str | None = None,
) -> CandidateVersion:
    """Re-import a complete config, optionally pinning its content hash."""

    if not isinstance(payload, Mapping):
        raise TypeError("candidate config payload must be a mapping")
    if "adapter_id" in payload and isinstance(payload.get("config"), Mapping):
        payload = payload["config"]
    version = CandidateVersion(config=payload)
    if expected_hash is not None and version.hash != expected_hash:
        raise ValueError("candidate config hash mismatch")
    return version
