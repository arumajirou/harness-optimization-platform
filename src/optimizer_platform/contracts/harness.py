"""Harness surface and adapter contract value objects.

The contracts in this module describe operator-controlled configuration and
evidence envelopes.  They do not execute an adapter or weaken a mandatory
policy.  SDK-specific types stay outside this module.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Any

HARNESS_SURFACES = {
    "H01": "task_decomposition",
    "H02": "supervisor_worker",
    "H03": "planning",
    "H04": "tool_policy",
    "H05": "retry_policy",
    "H06": "verification_order",
    "H07": "stop_policy",
    "H08": "context_policy",
    "H09": "memory_policy",
    "H10": "agent_count",
    "H11": "execution_mode",
    "H12": "workspace_profile",
    "H13": "diff_policy",
    "H14": "skill_policy",
    "H15": "audit_policy",
    "H16": "security_controls",
}


def _mapping(value: Any, field_name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{field_name} must be a mapping")  # noqa: TRY004
    return value


def _positive_int(value: Any, field_name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{field_name} must be a positive integer")


def _string_list(value: Any, field_name: str) -> None:
    if not isinstance(value, (list, tuple)) or any(
        not isinstance(item, str) or not item for item in value
    ):
        raise ValueError(f"{field_name} must be a list of non-empty strings")


def _non_negative_number(value: Any, field_name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise ValueError(f"{field_name} must be non-negative")


def _argv(value: Any, field_name: str) -> None:
    if (
        not isinstance(value, (list, tuple))
        or not value
        or any(not isinstance(item, str) or not item for item in value)
    ):
        raise ValueError(f"{field_name} must be a non-empty argv array")


def _command_mapping(value: Any, field_name: str) -> None:
    mapping = _mapping(value, field_name)
    for name, command in mapping.items():
        if not isinstance(name, str) or not name:
            raise ValueError(f"{field_name} names must be non-empty strings")
        _argv(command, f"{field_name}.{name}")


def _cost_mapping(value: Any, field_name: str) -> None:
    mapping = _mapping(value, field_name)
    for name, cost in mapping.items():
        if not isinstance(name, str) or not name:
            raise ValueError(f"{field_name} names must be non-empty strings")
        if isinstance(cost, bool) or not isinstance(cost, int) or cost < 0:
            raise ValueError(f"{field_name}.{name} must be a non-negative integer")


_SKILL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_SKILL_VERSION = re.compile(
    r"^(?:v?\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?|[0-9a-fA-F]{40})$"
)
_MUTABLE_SKILL_VERSIONS = {"latest", "main", "master"}


def validate_skill_reference(reference: Any) -> None:
    """Require an immutable semantic version or full commit revision."""

    if not isinstance(reference, str) or any(char.isspace() for char in reference):
        raise ValueError("skill reference must include a fixed version")
    name, separator, version = reference.rpartition("@")
    if (
        not separator
        or not _SKILL_NAME.fullmatch(name)
        or not _SKILL_VERSION.fullmatch(version)
        or version.lower() in _MUTABLE_SKILL_VERSIONS
    ):
        raise ValueError("skill reference must include a fixed version")


def validate_harness_config(config: Mapping[str, Any]) -> None:
    """Validate editable surfaces without weakening protected policy."""

    if not isinstance(config, Mapping):
        raise ValueError("harness config must be a mapping")  # noqa: TRY004

    decomposition = config.get("task_decomposition")
    if decomposition is not None:
        value = _mapping(decomposition, "task_decomposition")
        if "max_subtasks" in value:
            _positive_int(value["max_subtasks"], "task_decomposition.max_subtasks")
        if "order" in value:
            order = value["order"]
            if (
                not isinstance(order, (list, tuple))
                or any(
                    isinstance(item, bool) or not isinstance(item, int) or item < 0
                    for item in order
                )
                or len(set(order)) != len(order)
            ):
                raise ValueError(
                    "task_decomposition.order must contain unique non-negative integers"
                )

    supervisor = config.get("supervisor_worker")
    if supervisor is not None:
        value = _mapping(supervisor, "supervisor_worker")
        if "enabled" in value and not isinstance(value["enabled"], bool):
            raise ValueError("supervisor_worker.enabled must be boolean")
        if "roles" in value:
            _string_list(value["roles"], "supervisor_worker.roles")
        if "commands" in value:
            _command_mapping(value["commands"], "supervisor_worker.commands")
            if value.get("enabled", False) and "supervisor" not in value["commands"]:
                raise ValueError(
                    "supervisor_worker.commands requires a supervisor command"
                )
        if "role_costs" in value:
            _cost_mapping(value["role_costs"], "supervisor_worker.role_costs")
        if "role_categories" in value:
            categories = _mapping(
                value["role_categories"], "supervisor_worker.role_categories"
            )
            allowed = {
                "target_agent",
                "candidate_generation",
                "reflection",
                "judge",
                "retries",
                "local_compute",
            }
            for role, category in categories.items():
                if not isinstance(role, str) or category not in allowed:
                    raise ValueError("supervisor_worker.role_categories is invalid")

    planning = config.get("planning")
    if planning is not None:
        value = _mapping(planning, "planning")
        if "enabled" in value and not isinstance(value["enabled"], bool):
            raise ValueError("planning.enabled must be boolean")
        if "replan_on" in value:
            _string_list(value["replan_on"], "planning.replan_on")
            if any(
                condition not in {"failed", "always"}
                for condition in value["replan_on"]
            ):
                raise ValueError("planning.replan_on only supports failed or always")
        if "commands" in value:
            _command_mapping(value["commands"], "planning.commands")
            if value.get("enabled", False) and "planner" not in value["commands"]:
                raise ValueError("planning.commands requires a planner command")
        if "role_costs" in value:
            _cost_mapping(value["role_costs"], "planning.role_costs")
        if "role_categories" in value:
            categories = _mapping(value["role_categories"], "planning.role_categories")
            allowed = {
                "target_agent",
                "candidate_generation",
                "reflection",
                "judge",
                "retries",
                "local_compute",
            }
            for role, category in categories.items():
                if not isinstance(role, str) or category not in allowed:
                    raise ValueError("planning.role_categories is invalid")

    for field_name in ("tool_allowlist", "verification_order", "additional_verifiers"):
        if field_name in config:
            _string_list(config[field_name], field_name)

    tool_policy = config.get("tool_policy")
    if tool_policy is not None:
        value = _mapping(tool_policy, "tool_policy")
        for child in ("allowed_tools", "priority"):
            if child in value:
                _string_list(value[child], f"tool_policy.{child}")

    retry = config.get("retry_policy")
    if retry is not None:
        value = _mapping(retry, "retry_policy")
        if "max_attempts" in value:
            _positive_int(value["max_attempts"], "retry_policy.max_attempts")
        if "backoff_seconds" in value:
            _non_negative_number(
                value["backoff_seconds"], "retry_policy.backoff_seconds"
            )

    verification_policy = config.get("verification_policy")
    if verification_policy is not None and _mapping(
        verification_policy, "verification_policy"
    ).get("skip_mandatory", False):
        raise ValueError("mandatory verification cannot be skipped")

    stop = config.get("stop_policy")
    if stop is not None:
        value = _mapping(stop, "stop_policy")
        if "timeout_seconds" in value and (
            isinstance(value["timeout_seconds"], bool)
            or not isinstance(value["timeout_seconds"], (int, float))
            or value["timeout_seconds"] <= 0
        ):
            raise ValueError("stop_policy.timeout_seconds must be positive")
        for child in ("max_turns", "max_no_progress"):
            if child in value:
                _positive_int(value[child], f"stop_policy.{child}")

    context = config.get("context_policy")
    if context is not None:
        value = _mapping(context, "context_policy")
        if "max_chars" in value and (
            isinstance(value["max_chars"], bool)
            or not isinstance(value["max_chars"], int)
            or value["max_chars"] < 0
        ):
            raise ValueError("context_policy.max_chars must be a non-negative integer")
        for child in ("include_history", "compress"):
            if child in value and not isinstance(value[child], bool):
                raise ValueError(f"context_policy.{child} must be boolean")

    memory = config.get("memory_policy")
    if memory is not None:
        value = _mapping(memory, "memory_policy")
        if "enabled" in value and not isinstance(value["enabled"], bool):
            raise ValueError("memory_policy.enabled must be boolean")
        splits = value.get("allowed_splits", [])
        _string_list(splits, "memory_policy.allowed_splits")
        if "test" in splits:
            raise ValueError("test split must never enter optimizer memory")
        if value.get("secret_protection", True) is not True:
            raise ValueError("memory secret protection cannot be disabled")
        if "save" in value:
            save = _mapping(value["save"], "memory_policy.save")
            for child in ("key", "value"):
                if not isinstance(save.get(child), str) or not save[child]:
                    raise ValueError(
                        f"memory_policy.save.{child} must be a non-empty string"
                    )
            if "split" in save and (
                not isinstance(save["split"], str) or not save["split"]
            ):
                raise ValueError("memory_policy.save.split must be a non-empty string")
        if "search" in value and not isinstance(value["search"], str):
            raise ValueError("memory_policy.search must be a string")
        if "forget" in value:
            _string_list(value["forget"], "memory_policy.forget")

    if "agent_count" in config:
        _positive_int(config["agent_count"], "agent_count")
    if "agents" in config:
        agents = config["agents"]
        if not isinstance(agents, (list, tuple)) or not agents:
            raise ValueError("agents must be a non-empty list")
        roles: set[str] = set()
        allowed_categories = {
            "target_agent",
            "candidate_generation",
            "reflection",
            "judge",
            "retries",
            "local_compute",
        }
        for index, agent in enumerate(agents):
            value = _mapping(agent, f"agents[{index}]")
            agent_role = value.get("role")
            if not isinstance(agent_role, str) or not agent_role or agent_role in roles:
                raise ValueError("agents roles must be unique non-empty strings")
            roles.add(agent_role)
            _argv(value.get("command"), f"agents[{index}].command")
            if "cost_micro_usd" in value and (
                isinstance(value["cost_micro_usd"], bool)
                or not isinstance(value["cost_micro_usd"], int)
                or value["cost_micro_usd"] < 0
            ):
                raise ValueError("agents cost_micro_usd must be a non-negative integer")
            if value.get("cost_category", "target_agent") not in allowed_categories:
                raise ValueError("agents cost_category is invalid")
            if "input" in value and not isinstance(value["input"], str):
                raise ValueError("agents input must be a string")
        if config.get("agent_count", 1) != len(agents):
            raise ValueError("agent_count must equal the number of agents")
    if config.get("execution_mode", "sequential") not in {
        "sequential",
        "parallel",
        "dag",
        "event_driven",
    }:
        raise ValueError("unsupported execution_mode")
    if "workspace_profile" in config and (
        not isinstance(config["workspace_profile"], str)
        or not config["workspace_profile"]
    ):
        raise ValueError("workspace_profile must be a non-empty string")

    diff = config.get("diff_policy")
    if diff is not None:
        value = _mapping(diff, "diff_policy")
        paths = value.get("allowed_paths", [])
        _string_list(paths, "diff_policy.allowed_paths")
        for path in paths:
            if path.startswith("/") or ".." in path.split("/"):
                raise ValueError(
                    "diff_policy.allowed_paths must be relative safe paths"
                )
        for child in ("auto_fix", "revert_on_failure"):
            if child in value and not isinstance(value[child], bool):
                raise ValueError(f"diff_policy.{child} must be boolean")

    skill = config.get("skill_policy")
    if skill is not None:
        value = _mapping(skill, "skill_policy")
        if "enabled" in value and not isinstance(value["enabled"], bool):
            raise ValueError("skill_policy.enabled must be boolean")
        if "skills" in value:
            _string_list(value["skills"], "skill_policy.skills")
            for reference in value["skills"]:
                validate_skill_reference(reference)
        if "trigger_conditions" in value:
            _mapping(value["trigger_conditions"], "skill_policy.trigger_conditions")
        if "commands" in value:
            _command_mapping(value["commands"], "skill_policy.commands")
        if "role_costs" in value:
            _cost_mapping(value["role_costs"], "skill_policy.role_costs")
        if "role_categories" in value:
            categories = _mapping(
                value["role_categories"], "skill_policy.role_categories"
            )
            allowed = {
                "target_agent",
                "candidate_generation",
                "reflection",
                "judge",
                "retries",
                "local_compute",
            }
            for skill, category in categories.items():
                if not isinstance(skill, str) or category not in allowed:
                    raise ValueError("skill_policy.role_categories is invalid")

    audit = config.get("audit_policy")
    if audit is not None:
        value = _mapping(audit, "audit_policy")
        if value.get("level", "standard") not in {"minimal", "standard", "detailed"}:
            raise ValueError("unsupported audit_policy.level")
        if (
            value.get("redaction", True) is not True
            or value.get("mandatory_evidence", True) is not True
        ):
            raise ValueError("mandatory evidence and redaction cannot be disabled")

    controls = config.get("security_controls", [])
    _string_list(controls, "security_controls")
    for control in controls:
        if control.startswith("disable_") or control in {
            "allow_dangerous",
            "no_sandbox",
        }:
            raise ValueError(f"weakening security control is not allowed: {control}")


@dataclass(frozen=True)
class AdapterDescriptor:
    id: str
    source_url: str
    revision: str
    license_status: str
    capabilities: frozenset[str]
    integration_stage: str = "I0"

    def __post_init__(self) -> None:
        if not self.id or not self.source_url or not self.revision:
            raise ValueError("adapter id, source_url and fixed revision are required")
        if self.revision in {"main", "master"}:
            raise ValueError("adapter revision must be a fixed commit or tag")
        if self.license_status not in {"verified", "unverified", "review_required"}:
            raise ValueError("invalid license verification state")
        if self.integration_stage not in {"I0", "I1", "I2", "I3", "I4"}:
            raise ValueError("integration_stage must be I0 through I4")
        object.__setattr__(self, "capabilities", frozenset(self.capabilities))

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "source_url": self.source_url,
            "revision": self.revision,
            "license_status": self.license_status,
            "capabilities": sorted(self.capabilities),
            "integration_stage": self.integration_stage,
        }


@dataclass(frozen=True)
class CostObservation:
    category: str
    status: str
    amount_micro_usd: int | None = None
    reason: str | None = None
    evidence_ref: str | None = None

    def __post_init__(self) -> None:
        if not self.category:
            raise ValueError("cost category is required")
        if self.status not in {"MEASURED", "NOT_APPLICABLE", "UNKNOWN"}:
            raise ValueError("invalid cost observation status")
        if self.status == "MEASURED":
            if (
                isinstance(self.amount_micro_usd, bool)
                or not isinstance(self.amount_micro_usd, int)
                or self.amount_micro_usd < 0
            ):
                raise ValueError("MEASURED cost requires a non-negative integer amount")
        elif self.amount_micro_usd is not None:
            raise ValueError("only MEASURED cost may carry an amount")
        if self.status == "NOT_APPLICABLE" and not self.reason:
            raise ValueError("NOT_APPLICABLE cost requires an explicit reason")

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "status": self.status,
            "amount_micro_usd": self.amount_micro_usd,
            "reason": self.reason,
            "evidence_ref": self.evidence_ref,
        }


@dataclass(frozen=True)
class HarnessConfig:
    schema_version: int = 1
    parent_hash: str | None = None
    config: Mapping[str, Any] = field(default_factory=dict)
    policy_refs: Mapping[str, str] = field(default_factory=dict)
    artifact_digest: str | None = None

    def __post_init__(self) -> None:
        if self.schema_version != 1:
            raise ValueError("unsupported HarnessConfig schema_version")
        validate_harness_config(self.config)
        object.__setattr__(self, "config", dict(self.config))
        object.__setattr__(self, "policy_refs", dict(self.policy_refs))

    @classmethod
    def from_candidate(cls, version) -> HarnessConfig:
        return cls(parent_hash=version.parent_hash, config=version.to_payload())

    def to_payload(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "parent_hash": self.parent_hash,
            "config": dict(self.config),
            "policy_refs": dict(self.policy_refs),
            "artifact_digest": self.artifact_digest,
        }


@dataclass(frozen=True)
class EvidenceManifest:
    task_id: str
    task_revision: str
    split: str
    environment_digest: str
    verifier_revision: str
    artifact_digest: str
    execution_hash: str
    success: bool | None = None

    def __post_init__(self) -> None:
        for field_name in (
            "task_id",
            "task_revision",
            "environment_digest",
            "verifier_revision",
            "artifact_digest",
            "execution_hash",
        ):
            if not getattr(self, field_name):
                raise ValueError(f"{field_name} is required")
        if self.split not in {"train", "validation", "test"}:
            raise ValueError("invalid evidence split")
        if self.success is not None and not isinstance(self.success, bool):
            raise ValueError("evidence success must be boolean or unknown")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PromotionEvidence:
    candidate_hash: str
    evaluation_id: str
    policy_version: str
    split_version: str
    baseline_hash: str
    expected_generation: int

    def __post_init__(self) -> None:
        for field_name in (
            "candidate_hash",
            "evaluation_id",
            "policy_version",
            "split_version",
            "baseline_hash",
        ):
            if not getattr(self, field_name):
                raise ValueError(f"{field_name} is required")
        if (
            isinstance(self.expected_generation, bool)
            or not isinstance(self.expected_generation, int)
            or self.expected_generation < 0
        ):
            raise ValueError("expected_generation must be a non-negative integer")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
