"""Validated runtime configuration and executable adapter composition."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse

from optimizer_platform.bootstrap.experiment_runner import ExperimentRunner
from optimizer_platform.contracts.execution import COST_CATEGORIES, CostBreakdown
from optimizer_platform.contracts.reconciliation import TrialBindingStore, TrialReconciler
from optimizer_platform.contracts.study import StudyResumer
from optimizer_platform.integrations.evaluators.independent import IndependentVerifier
from optimizer_platform.integrations.fakes import FakeOptimizerA, FakeOptimizerB
from optimizer_platform.integrations.models.model_runner import ModelBackendRunner
from optimizer_platform.integrations.models.openai_compatible import OpenAICompatibleModelBackend
from optimizer_platform.integrations.optimizers.optuna_adapter import OptunaOptimizer
from optimizer_platform.integrations.sandboxes.local import LocalSandboxRunner
from optimizer_platform.integrations.sandboxes.local_harness import LocalHarnessExecutor

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_SECRET_KEYS = {
    "api_key",
    "access_token",
    "auth_token",
    "password",
    "secret",
    "authorization",
}


class RuntimeConfigError(ValueError):
    pass


def _argv(value: Any, label: str) -> tuple[str, ...]:
    if (
        not isinstance(value, (list, tuple))
        or not value
        or any(not isinstance(item, str) or not item for item in value)
    ):
        raise RuntimeConfigError(f"{label} must be a non-empty argv array")
    return tuple(value)


def _local_task_commands(task: Mapping[str, Any], label: str) -> list[tuple[str, ...]]:
    commands: list[tuple[str, ...]] = []
    if task.get("command") is not None:
        commands.append(_argv(task["command"], f"{label} command"))
    steps = task.get("steps")
    if steps is not None:
        if not isinstance(steps, (list, tuple)) or not steps:
            raise RuntimeConfigError(f"{label} steps must be a non-empty list")
        for index, step in enumerate(steps):
            if not isinstance(step, Mapping):
                raise RuntimeConfigError(f"{label} step {index} must be a mapping")
            commands.append(
                _argv(step.get("command"), f"{label} step {index} command")
            )
    elif task.get("command") is None:
        raise RuntimeConfigError(f"{label} command is required")
    return commands


def _reject_secrets(value: Any, key: str = "") -> None:
    if key.lower() in _SECRET_KEYS:
        raise RuntimeConfigError(f"secret value is not allowed in runtime config: {key}")
    if isinstance(value, Mapping):
        for child_key, child in value.items():
            _reject_secrets(child, str(child_key))
    elif isinstance(value, (list, tuple)):
        for child in value:
            _reject_secrets(child, key)


def _validate_config(config: Mapping[str, Any]) -> None:
    _reject_secrets(config)
    executor = config.get("executor")
    if executor not in {"local", "model_backend"}:
        raise RuntimeConfigError("executor must be local or model_backend")
    if not isinstance(config.get("workspace_root"), str) or not config["workspace_root"]:
        raise RuntimeConfigError("workspace_root is required")
    timeout = config.get("timeout_seconds", 30)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        raise RuntimeConfigError("timeout_seconds must be positive")
    tasks = config.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        raise RuntimeConfigError("tasks must be a non-empty list")
    registry = config.get("task_registry")
    if not isinstance(registry, list) or not registry:
        raise RuntimeConfigError("task_registry must be a non-empty list")
    verifiers = config.get("verifiers")
    if not isinstance(verifiers, Mapping) or not verifiers:
        raise RuntimeConfigError("verifiers must be a non-empty mapping")
    for name, command in verifiers.items():
        _argv(command, f"verifier {name}")
    registry_keys = set()
    for item in registry:
        if not isinstance(item, Mapping):
            raise RuntimeConfigError("task_registry entries must be mappings")
        for field in ("task_id", "revision", "verifier_ref", "split", "environment_digest"):
            if not isinstance(item.get(field), str) or not item[field]:
                raise RuntimeConfigError(f"task_registry requires {field}")
        if item["verifier_ref"] not in verifiers:
            raise RuntimeConfigError(f"unknown verifier {item['verifier_ref']}")
        registry_keys.add((item["task_id"], item["revision"]))
    for task in tasks:
        if not isinstance(task, Mapping):
            raise RuntimeConfigError("tasks entries must be mappings")
        for field in ("task_id", "revision", "split", "verifier_ref", "environment_digest"):
            if not isinstance(task.get(field), str) or not task[field]:
                raise RuntimeConfigError(f"task requires {field}")
        if (task["task_id"], task["revision"]) not in registry_keys:
            raise RuntimeConfigError(f"task {task['task_id']} is missing from task_registry")
        if task["verifier_ref"] not in verifiers:
            raise RuntimeConfigError(f"unknown verifier {task['verifier_ref']}")
        if executor == "local":
            _local_task_commands(task, f"task {task['task_id']}")
        elif not isinstance(task.get("input", task.get("prompt", "")), str):
            raise RuntimeConfigError("model task input/prompt must be a string")
    if executor == "local":
        commands = config.get("allowed_commands")
        if not isinstance(commands, list) or not commands:
            raise RuntimeConfigError("allowed_commands is required for local executor")
        allowed = {_argv(command, "allowed command") for command in commands}
        for task in tasks:
            for command in _local_task_commands(task, f"task {task['task_id']}"):
                if command not in allowed:
                    raise RuntimeConfigError(
                        f"task {task['task_id']} command is not in the operator allowlist"
                    )
    else:
        model = config.get("model_backend")
        if not isinstance(model, Mapping) or not isinstance(model.get("base_url"), str):
            raise RuntimeConfigError("model_backend.base_url is required")
        if model.get("allow_external", False):
            raise RuntimeConfigError("external live model calls are not authorized by this CLI")
        parsed = urlparse(model["base_url"])
        if parsed.scheme not in {"http", "https"} or parsed.hostname not in _LOOPBACK_HOSTS:
            raise RuntimeConfigError("CLI model_backend requires a loopback mock/local URL")
    optimizer = config.get("optimizer", {"type": "none"})
    if not isinstance(optimizer, Mapping) or optimizer.get("type", "none") not in {
        "none",
        "optuna",
        "fake_a",
        "fake_b",
    }:
        raise RuntimeConfigError("unsupported optimizer type")
    for field in ("reservation_micro_usd", "baseline_reservation_micro_usd"):
        value = config.get(field, 1_000_000)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise RuntimeConfigError(f"{field} must be a positive integer")


def load_runtime_config(path: str | Path) -> dict[str, Any]:
    try:
        config = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeConfigError(f"could not read runtime config: {exc}") from exc
    if not isinstance(config, dict):
        raise RuntimeConfigError("runtime config must be a JSON object")
    _validate_config(config)
    return config


def _response_cost(result: Mapping[str, Any]) -> int | None:
    value = result.get("cost_micro_usd")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("model returned invalid cost_micro_usd")
    return value


def _cost_from_dict(value: Any) -> CostBreakdown | None:
    if value is None:
        return None
    if not isinstance(value, Mapping) or set(value) != set(COST_CATEGORIES):
        raise RuntimeConfigError("optimizer cost_breakdown must explicitly cover every category")
    return CostBreakdown(**dict(value))


def _optimizer(config: Mapping[str, Any]):
    spec = config.get("optimizer", {"type": "none"})
    kind = spec.get("type", "none")
    if kind == "none":
        return None
    cost = _cost_from_dict(spec.get("cost_breakdown"))
    if kind == "optuna":
        return OptunaOptimizer(
            parameter=spec.get("parameter", "reasoning_policy"),
            low=spec.get("low", 1),
            high=spec.get("high", 8),
            choices=spec.get("choices"),
            storage=spec.get("storage"),
            cost_breakdown=cost,
        )
    options = spec.get("options", [{"prompt_ref": "p-optimized"}])
    feedback = spec.get("feedback", [1.0])
    if kind == "fake_a":
        return FakeOptimizerA(options=options, feedback=feedback, cost_breakdown=cost)
    return FakeOptimizerB(options=options, feedback=feedback, cost_breakdown=cost)


def build_executable_application(
    store,
    experiment_id: str,
    config: Mapping[str, Any],
) -> ExperimentRunner:
    _validate_config(config)
    workspace_root = Path(config["workspace_root"])
    verifiers = {name: _argv(command, name) for name, command in config["verifiers"].items()}
    registry = {
        (item["task_id"], item["revision"]): dict(item)
        for item in config["task_registry"]
    }
    if config["executor"] == "local":
        runner = LocalHarnessExecutor(
            workspace_root,
            allowed_commands={
                _argv(command, "allowed command")
                for command in config["allowed_commands"]
            },
            timeout_seconds=config.get("timeout_seconds", 30),
            local_compute_rate_micro_usd_per_second=config.get(
                "local_compute_rate_micro_usd_per_second"
            ),
        )
    else:
        model = dict(config["model_backend"])
        allowed_keys = {
            "base_url",
            "model_ref",
            "api_key_env",
            "timeout",
            "timeout_seconds",
            "max_attempts",
            "reasoning_policy",
            "reasoning_supported",
            "input_price_micro_usd_per_token",
            "output_price_micro_usd_per_token",
            "allow_external",
        }
        unknown = set(model) - allowed_keys
        if unknown:
            raise RuntimeConfigError(f"unknown model_backend settings: {sorted(unknown)}")
        if model.get("api_key_env") is not None:
            raise RuntimeConfigError("model_backend credentials are not supported by this CLI")
        timeout = model.get("timeout_seconds", model.get("timeout", 10))
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
            raise RuntimeConfigError("model_backend timeout must be positive")
        backend = OpenAICompatibleModelBackend(
            base_url=model["base_url"],
            model_ref=model.get("model_ref"),
            api_key_env=None,
            timeout_seconds=timeout,
            max_attempts=model.get("max_attempts", 1),
            allow_external=False,
            reasoning_policy=model.get("reasoning_policy"),
            reasoning_supported=model.get("reasoning_supported", False),
            input_price_micro_usd_per_token=model.get(
                "input_price_micro_usd_per_token"
            ),
            output_price_micro_usd_per_token=model.get(
                "output_price_micro_usd_per_token"
            ),
            cost_resolver=_response_cost,
        )
        runner = ModelBackendRunner(backend, workspace_root=workspace_root)
    verifier = IndependentVerifier(
        verifiers=verifiers,
        task_registry=registry,
        workspace_root=workspace_root,
        timeout_seconds=config.get(
            "verifier_timeout_seconds", config.get("timeout_seconds", 30)
        ),
    )
    optimizer = _optimizer(config)
    if optimizer is not None:
        # The experiment identifier is fixed here, so bind the durable study
        # before anything can ask.  A missing resume capability is rejected
        # at startup, never silently downgraded to an ephemeral study.
        if isinstance(optimizer, StudyResumer):
            optimizer.resume_study(store, experiment_id)
        if config.get("optimizer", {}).get("type", "none") == "optuna":
            if not isinstance(optimizer, StudyResumer):
                raise RuntimeConfigError("optuna optimizer must expose the study-resume port")
            if not isinstance(optimizer, TrialReconciler) or not isinstance(store, TrialBindingStore):
                # Ask/tell reconciliation needs both ports; detect the gap
                # before startup instead of losing notifications silently.
                raise RuntimeConfigError(
                    "optuna reconciliation requires the trial-reconcile and trial-binding ports"
                )
    tasks = config["tasks"]
    first_registry = config["task_registry"][0]
    store.update_experiment_details(
        experiment_id,
        {
            "execution_mode": "executable",
            "tasks": tasks,
            "task_revision": config.get("task_revision", tasks[0]["revision"]),
            "environment_revision": config.get(
                "environment_revision", tasks[0]["environment_digest"]
            ),
            "verifier_revision": config.get(
                "verifier_revision",
                first_registry.get("verifier_revision", "unknown-verifier"),
            ),
            "optimizer_enabled": optimizer is not None,
            "optimizer_source": config.get("optimizer", {}).get("type", "none"),
            "reservation_micro_usd": config.get("reservation_micro_usd", 1_000_000),
            "baseline_reservation_micro_usd": config.get(
                "baseline_reservation_micro_usd", 1_000_000
            ),
            "cost_known": config.get("cost_known", True),
        },
    )
    return ExperimentRunner(
        store=store,
        runner=runner,
        evaluator=verifier,
        optimizer=optimizer,
        budget=store,
        registry=store,
        events=store,
    )
