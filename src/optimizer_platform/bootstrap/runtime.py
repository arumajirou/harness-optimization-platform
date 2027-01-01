"""Validated runtime configuration and executable adapter composition."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlparse

from optimizer_platform.bootstrap.experiment_runner import ExperimentRunner
from optimizer_platform.contracts.execution import COST_CATEGORIES, CostBreakdown
from optimizer_platform.contracts.reconciliation import (
    TrialBindingStore,
    TrialReconciler,
)
from optimizer_platform.contracts.study import StudyResumer
from optimizer_platform.contracts.ports import ModelBackend
from optimizer_platform.integrations.evaluators.independent import IndependentVerifier
from optimizer_platform.integrations.fakes import FakeOptimizerA, FakeOptimizerB
from optimizer_platform.integrations.models.model_runner import ModelBackendRunner
from optimizer_platform.integrations.models.openai_compatible import (
    OpenAICompatibleModelBackend,
)
from optimizer_platform.integrations.models.residency_guard import (
    ResidencyGuardedModelBackend,
)
from optimizer_platform.integrations.optimizers.optuna_adapter import OptunaOptimizer
from optimizer_platform.integrations.sandboxes.local_harness import LocalHarnessExecutor
from optimizer_platform.modules.operations.model_residency import ResidencyController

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
        "strands",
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


_STRANDS_MARKER_KIND = "OneOf"
_STRANDS_EVALUATOR_KIND = "Contains"
_STRANDS_SPLIT_ROLES = ("train", "validation", "test")
_STRANDS_BUDGET_KEYS = ("max_rollouts", "max_iterations")
_STRANDS_CASE_FIELDS = ("name", "input", "expected_output")


def _strands_optimizer(
    spec: Mapping[str, Any],
    cost: CostBreakdown | None,
    *,
    sdk_module: Any = None,
    sdk_version: str | None = None,
):
    """Wire the strands kind: declarative config -> SDK ports -> study session.

    The SDK is resolved lazily (injected ``sdk_module`` for offline tests,
    otherwise the pinned extra); config errors are rejected here, never
    guessed.  Study binding/resume/reconcile stay with the F01/F02 session
    ports, so the factory path reuses the durable foundation.
    """

    base_dir = spec.get("base_dir")
    if not isinstance(base_dir, str) or not base_dir:
        raise RuntimeConfigError("strands base_dir is required")
    space_spec = spec.get("space")
    if not isinstance(space_spec, Mapping) or not space_spec:
        raise RuntimeConfigError("strands space must be a non-empty mapping")
    cases_spec = spec.get("cases")
    if not isinstance(cases_spec, list) or not cases_spec:
        raise RuntimeConfigError("strands cases must be a non-empty list")
    evaluators_spec = spec.get("evaluators")
    if not isinstance(evaluators_spec, list) or not evaluators_spec:
        raise RuntimeConfigError("strands evaluators must be a non-empty list")

    seed = spec.get("seed", 0)
    if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
        raise RuntimeConfigError("strands seed must be a non-negative integer")
    proposals = spec.get("proposals_per_iteration", 2)
    if isinstance(proposals, bool) or not isinstance(proposals, int) or proposals <= 0:
        raise RuntimeConfigError(
            "strands proposals_per_iteration must be a positive integer"
        )

    # The template is validated before the SDK is touched: config errors must
    # not depend on whether the optional extra happens to be installed.
    from optimizer_platform.integrations.optimizers.strands_evals import (
        build_task_from_template,
    )

    template = spec.get("task_template")
    if template is None:
        raise RuntimeConfigError("strands task_template is required")
    try:
        build_task = build_task_from_template(template, tuple(space_spec))
    except (TypeError, ValueError) as exc:
        raise RuntimeConfigError(f"strands task_template is invalid: {exc}") from exc

    sdk = sdk_module
    if sdk is None:
        # Lazy resolution of the pinned extra: ``strands_evals.optimization``
        # re-exports the search symbols; Case/Experiment/Contains live in
        # their canonical submodules (the f08 real-SDK import convention).
        try:
            import strands_evals.optimization as _optimization  # type: ignore[import-not-found]
            from strands_evals.case import Case as _Case  # type: ignore[import-not-found]
            from strands_evals.evaluators.deterministic import (  # type: ignore[import-not-found]
                Contains as _Contains,
            )
            from strands_evals.experiment import (  # type: ignore[import-not-found]
                Experiment as _Experiment,
            )
        except ImportError as exc:  # pragma: no cover - depends on extra
            raise RuntimeError(
                "strands_evals.optimization is not installed; install the pinned "
                "'strands-agents-evals[optimization]' extra"
            ) from exc
        sdk = SimpleNamespace(
            OneOf=_optimization.OneOf,
            Budget=_optimization.Budget,
            Split=_optimization.Split,
            Optimizer=_optimization.Optimizer,
            OptimizationResult=_optimization.OptimizationResult,
            Case=_Case,
            Experiment=_Experiment,
            Contains=_Contains,
        )

    space: dict[str, Any] = {}
    for key, marker in space_spec.items():
        if not isinstance(key, str) or not key:
            raise RuntimeConfigError("strands space keys must be non-empty strings")
        if (
            not isinstance(marker, Mapping)
            or marker.get("kind") != _STRANDS_MARKER_KIND
        ):
            raise RuntimeConfigError(
                f"strands space {key!r}: unsupported marker (OneOf only)"
            )
        options = marker.get("options")
        if (
            not isinstance(options, list)
            or not options
            or any(not isinstance(option, str) or not option for option in options)
        ):
            raise RuntimeConfigError(
                f"strands space {key!r} options must be a non-empty string list"
            )
        if len(set(options)) != len(options):
            raise RuntimeConfigError(f"strands space {key!r} options must be unique")
        default = marker.get("default")
        if default is not None and default not in options:
            raise RuntimeConfigError(
                f"strands space {key!r} default must be one of the options"
            )
        space[key] = (
            sdk.OneOf(*options)
            if default is None
            else sdk.OneOf(*options, default=default)
        )

    case_by_name: dict[str, Any] = {}
    for index, case in enumerate(cases_spec):
        if not isinstance(case, Mapping):
            raise RuntimeConfigError(f"strands cases[{index}] must be a mapping")
        for field in _STRANDS_CASE_FIELDS:
            if not isinstance(case.get(field), str) or not case[field]:
                raise RuntimeConfigError(
                    f"strands cases[{index}] requires non-empty {field}"
                )
        if case["name"] in case_by_name:
            raise RuntimeConfigError(
                f"strands case name {case['name']!r} is duplicated"
            )
        case_by_name[case["name"]] = sdk.Case(
            name=case["name"],
            input=case["input"],
            expected_output=case["expected_output"],
        )

    evaluators: list[Any] = []
    for index, evaluator in enumerate(evaluators_spec):
        if not isinstance(evaluator, Mapping):
            raise RuntimeConfigError(f"strands evaluators[{index}] must be a mapping")
        if evaluator.get("kind") != _STRANDS_EVALUATOR_KIND:
            raise RuntimeConfigError(
                f"strands evaluators[{index}]: unsupported evaluator (Contains only)"
            )
        args = evaluator.get("args")
        if (
            not isinstance(args, list)
            or len(args) != 1
            or not isinstance(args[0], str)
            or not args[0]
        ):
            raise RuntimeConfigError(
                f"strands evaluators[{index}] requires exactly one non-empty string arg"
            )
        evaluators.append(sdk.Contains(args[0]))
    experiment = sdk.Experiment(
        cases=list(case_by_name.values()), evaluators=evaluators
    )

    split: Any = None
    split_spec = spec.get("split")
    if split_spec is not None:
        if not isinstance(split_spec, Mapping) or not split_spec:
            raise RuntimeConfigError(
                "strands split must be a non-empty mapping when set"
            )
        split_kwargs: dict[str, list[Any]] = {}
        for role, names in split_spec.items():
            if role not in _STRANDS_SPLIT_ROLES:
                raise RuntimeConfigError(
                    f"strands split role {role!r} is not train/validation/test"
                )
            if not isinstance(names, list) or not names:
                raise RuntimeConfigError(
                    f"strands split {role} must be a non-empty list of case names"
                )
            seen: set[str] = set()
            resolved: list[Any] = []
            for name in names:
                if not isinstance(name, str) or name not in case_by_name:
                    raise RuntimeConfigError(
                        f"strands split {role} references unknown case {name!r}"
                    )
                if name in seen:
                    raise RuntimeConfigError(
                        f"strands split {role} lists case {name!r} twice"
                    )
                seen.add(name)
                resolved.append(case_by_name[name])
            split_kwargs[role] = resolved
        split = sdk.Split(**split_kwargs)

    budget: Any = None
    budget_spec = spec.get("budget")
    if budget_spec is not None:
        if not isinstance(budget_spec, Mapping) or not budget_spec:
            raise RuntimeConfigError(
                "strands budget must be a non-empty mapping when set"
            )
        for key, value in budget_spec.items():
            if key not in _STRANDS_BUDGET_KEYS:
                raise RuntimeConfigError(f"strands budget key {key!r} is not supported")
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise RuntimeConfigError(
                    f"strands budget {key} must be a positive integer"
                )
        budget = sdk.Budget(**dict(budget_spec))

    from optimizer_platform.integrations.optimizers.strands_evals import (
        StrandsStudySession,
    )

    return StrandsStudySession(
        experiment=experiment,
        space=space,
        build_task=build_task,
        base_dir=base_dir,
        seed=seed,
        split=split,
        budget=budget,
        proposals_per_iteration=proposals,
        cost_breakdown=cost,
        sdk_module=sdk,
        sdk_version=sdk_version,
    )


def _optimizer(
    config: Mapping[str, Any],
    *,
    sdk_module: Any = None,
    sdk_version: str | None = None,
):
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
    if kind == "strands":
        return _strands_optimizer(
            spec, cost, sdk_module=sdk_module, sdk_version=sdk_version
        )
    options = spec.get("options", [{"prompt_ref": "p-optimized"}])
    feedback = spec.get("feedback", [1.0])
    if kind == "fake_a":
        return FakeOptimizerA(options=options, feedback=feedback, cost_breakdown=cost)
    return FakeOptimizerB(options=options, feedback=feedback, cost_breakdown=cost)


_RESIDENCY_KEYS = {
    "budget_mib",
    "ttl_seconds",
    "queue_maxsize",
    "breaker_threshold",
    "breaker_cooldown_seconds",
    "bindings",
    "aliases",
    "model_fingerprints",
    "vram_mib",
    "enforce",
    "max_admission_retries",
}


def _residency_controller(config: Any) -> tuple[ResidencyController, int]:
    """Build the fail-closed residency controller from validated runtime config."""
    if not isinstance(config, Mapping):
        raise RuntimeConfigError("model_residency must be a mapping")
    unknown = set(config) - _RESIDENCY_KEYS
    if unknown:
        raise RuntimeConfigError(f"unknown model_residency settings: {sorted(unknown)}")
    enforce = config.get("enforce", False)
    if not isinstance(enforce, bool):
        raise RuntimeConfigError("model_residency.enforce must be a boolean")
    max_retries = config.get("max_admission_retries", 2)
    if isinstance(max_retries, bool) or not isinstance(max_retries, int) or max_retries < 0:
        raise RuntimeConfigError("model_residency.max_admission_retries must be a non-negative integer")
    controller = ResidencyController(
        budget_mib=int(config.get("budget_mib", 16384)),
        ttl_seconds=float(config.get("ttl_seconds", 3600)),
        queue_maxsize=int(config.get("queue_maxsize", 8)),
        breaker_threshold=int(config.get("breaker_threshold", 5)),
        breaker_cooldown_seconds=float(config.get("breaker_cooldown_seconds", 60)),
        strict=enforce,
        max_admission_retries=max_retries,
    )
    fingerprints = config.get("model_fingerprints", {})
    if not isinstance(fingerprints, Mapping):
        raise RuntimeConfigError("model_residency.model_fingerprints must be a mapping")
    for model, fingerprint in fingerprints.items():
        if not isinstance(model, str) or not isinstance(fingerprint, str) or not fingerprint:
            raise RuntimeConfigError("model fingerprints require non-empty strings")
        controller.register_model_fingerprint(model, fingerprint)
    bindings = config.get("bindings", {})
    if not isinstance(bindings, Mapping):
        raise RuntimeConfigError("model_residency.bindings must be a mapping")
    for workload, model in bindings.items():
        if not isinstance(workload, str) or not isinstance(model, str) or not model:
            raise RuntimeConfigError("bindings require non-empty workload/model strings")
        controller.affinity.bind(workload, model)
    aliases = config.get("aliases", {})
    if not isinstance(aliases, Mapping):
        raise RuntimeConfigError("model_residency.aliases must be a mapping")
    for alias, target in aliases.items():
        if not isinstance(alias, str) or not isinstance(target, str):
            raise RuntimeConfigError("aliases require non-empty strings")
        fingerprint = fingerprints.get(target) if isinstance(fingerprints.get(target), str) else None
        controller.register_alias(alias, target, fingerprint=fingerprint)
    vram = config.get("vram_mib", 0)
    if isinstance(vram, bool) or not isinstance(vram, int) or vram < 0:
        raise RuntimeConfigError("model_residency.vram_mib must be a non-negative integer")
    if enforce and vram < 1:
        # P0-03 (Issue #60): a zero reservation would bypass GPU lease
        # acquisition entirely; enforced production paths must reserve VRAM.
        raise RuntimeConfigError("model_residency.vram_mib must be >= 1 when enforce is true")
    return controller, vram


def build_executable_application(
    store,
    experiment_id: str,
    config: Mapping[str, Any],
    *,
    sdk_module: Any = None,
    sdk_version: str | None = None,
) -> ExperimentRunner:
    _validate_config(config)
    workspace_root = Path(config["workspace_root"])
    verifiers = {name: _argv(command, name) for name, command in config["verifiers"].items()}
    registry = {
        (item["task_id"], item["revision"]): dict(item)
        for item in config["task_registry"]
    }
    if config["executor"] == "local":
        runner: LocalHarnessExecutor | ModelBackendRunner = LocalHarnessExecutor(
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
        residency = config.get("model_residency")
        require = config.get("require_model_residency", False)
        if require and not (isinstance(residency, Mapping) and residency.get("enforce", False)):
            # P0-01 + Issue #60 item D: protected production paths fail closed
            # when the residency section is absent or unenforced; the
            # unguarded compatibility path stays available only when
            # require_model_residency is not set.
            raise RuntimeConfigError(
                "require_model_residency=true requires model_residency with enforce=true; "
                "protected production paths must not run unguarded"
            )
        if residency is not None:
            residency_controller, residency_vram = _residency_controller(residency)
            guarded_backend: ModelBackend = ResidencyGuardedModelBackend(
                backend, residency_controller, vram_mib=residency_vram
            )
        else:
            guarded_backend = backend
        runner = ModelBackendRunner(guarded_backend, workspace_root=workspace_root)
    verifier = IndependentVerifier(
        verifiers=verifiers,
        task_registry=registry,
        workspace_root=workspace_root,
        timeout_seconds=config.get(
            "verifier_timeout_seconds", config.get("timeout_seconds", 30)
        ),
    )
    optimizer = _optimizer(config, sdk_module=sdk_module, sdk_version=sdk_version)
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
