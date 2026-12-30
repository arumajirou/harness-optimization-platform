"""Local orchestration around the allowlisted sequential sandbox.

The low-level :class:`LocalSandboxRunner` remains the security boundary.  This
module only composes its calls; it never opens a network connection or starts
an unapproved command.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Any, cast

from optimizer_platform.contracts.capabilities import UnsupportedCapability
from optimizer_platform.contracts.execution import (
    COST_CATEGORIES,
    NOT_APPLICABLE,
    CostBreakdown,
    ExecutionRequest,
    ExecutionResult,
)
from optimizer_platform.contracts.harness import validate_skill_reference
from optimizer_platform.integrations.sandboxes.local import (
    LocalSandboxRunner,
    _safe_config,
)
from optimizer_platform.modules.execution.memory import (
    LocalMemory,
    validate_memory_entry,
)

_ABSOLUTE_PATH = re.compile(r"(?<![A-Za-z0-9_])/(?:[^/\s]+/)*[^/\s]*")
_WINDOWS_ABSOLUTE_PATH = re.compile(r"(?i)(?<![A-Za-z0-9_])(?:[A-Z]:[\\/]|\\\\)")
_PARENT_PATH = re.compile(r"(?<![A-Za-z0-9_])\.\.(?:/|\\)")


class LocalHarnessExecutor(LocalSandboxRunner):
    """Compose local subprocess calls for editable Harness surfaces."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._memory_lock = threading.RLock()

    def _validate_surfaces(self, config: Mapping[str, Any]) -> None:
        if "agents" in config and config.get("agent_count", 1) != len(config["agents"]):
            raise ValueError("agent_count must equal the number of agents")
        skill = config.get("skill_policy")
        if isinstance(skill, Mapping) and skill.get("enabled", False):
            skills = skill.get("skills")
            if not isinstance(skills, (list, tuple)) or not skills:
                raise ValueError(
                    "skill_policy requires at least one fixed-version skill"
                )
            commands = skill.get("commands")
            conditions = skill.get("trigger_conditions", {})
            if not isinstance(commands, Mapping) or not isinstance(conditions, Mapping):
                raise ValueError(
                    "skill_policy requires commands and trigger_conditions"
                )
            for reference in skills:
                validate_skill_reference(reference)
                if reference not in commands:
                    raise ValueError(f"skill {reference} requires a command")
                trigger = conditions.get(reference)
                if not isinstance(trigger, Mapping) or not trigger:
                    raise ValueError(f"skill {reference} requires trigger_conditions")
                if any(
                    key not in {"input_contains", "split", "event"} for key in trigger
                ):
                    raise ValueError(
                        f"skill {reference} has unsupported trigger conditions"
                    )
        memory = config.get("memory_policy")
        if (
            isinstance(memory, Mapping)
            and memory.get("enabled", False)
            and not memory.get("allowed_splits")
        ):
            raise ValueError("memory_policy requires explicit allowed_splits")
        planning = config.get("planning")
        if isinstance(planning, Mapping) and planning.get("enabled", False):
            commands = planning.get("commands")
            if not isinstance(commands, Mapping) or "planner" not in commands:
                raise ValueError("planning requires a planner command")
            if planning.get("replan_on") and "replan" not in commands:
                raise ValueError("planning.replan_on requires a replan command")
        supervisor = config.get("supervisor_worker")
        if isinstance(supervisor, Mapping) and supervisor.get("enabled", False):
            commands = supervisor.get("commands")
            if not isinstance(commands, Mapping) or "supervisor" not in commands:
                raise ValueError("supervisor_worker requires a supervisor command")

    @staticmethod
    def _role_cost(
        base: CostBreakdown, category: str, amount: int | None
    ) -> CostBreakdown:
        """Use an explicit role charge without hiding unknown local compute."""

        if category not in COST_CATEGORIES:
            raise ValueError(f"unknown cost category: {category}")
        values: dict[str, int | str | None] = {
            name: NOT_APPLICABLE for name in COST_CATEGORIES
        }
        values[category] = amount
        for name in ("local_compute", "retries"):
            if name == category:
                continue
            value = getattr(base, name)
            if value is None or value == NOT_APPLICABLE or isinstance(value, int):
                values[name] = value
        return CostBreakdown(**values)

    @staticmethod
    def _merge_costs(results: list[ExecutionResult]) -> CostBreakdown:
        if not results:
            return CostBreakdown()
        values: dict[str, int | str | None] = {}
        for category in COST_CATEGORIES:
            category_values = [
                getattr(result.cost_breakdown, category) for result in results
            ]
            if any(value is None for value in category_values):
                values[category] = None
            elif all(value == NOT_APPLICABLE for value in category_values):
                values[category] = NOT_APPLICABLE
            else:
                values[category] = sum(
                    0 if value == NOT_APPLICABLE else value for value in category_values
                )
        return CostBreakdown(**values)

    def _run_call(
        self,
        request: ExecutionRequest,
        *,
        role: str,
        command: tuple[str, ...],
        input_text: str | None = None,
        cost_category: str = "target_agent",
        cost_micro_usd: int | None = None,
        cost_declared: bool = False,
    ) -> ExecutionResult:
        task = dict(request.task or {})
        task["command"] = command
        task.pop("tool_candidates", None)
        task.pop("selected_tool", None)
        if input_text is not None:
            task["input"] = input_text
        subrequest = replace(
            request,
            task=task,
            idempotency_key=f"{request.idempotency_key}:{role}",
        )
        result = super().run(subrequest)
        if cost_declared:
            result = replace(
                result,
                cost_breakdown=self._role_cost(
                    result.cost_breakdown, cost_category, cost_micro_usd
                ),
            )
        return result

    @staticmethod
    def _status(results: list[ExecutionResult]) -> str:
        if any(result.terminal_status == "TIMED_OUT" for result in results):
            return "TIMED_OUT"
        if all(result.terminal_status == "SUCCEEDED" for result in results):
            return "SUCCEEDED"
        return "FAILED"

    def _composed_result(
        self,
        request: ExecutionRequest,
        results: list[tuple[str, ExecutionResult]],
        *,
        metadata: Mapping[str, Any] | None = None,
        primary_role: str | None = None,
    ) -> ExecutionResult:
        if not results:
            raise ValueError("at least one local call is required")
        primary = results[-1][1]
        if primary_role is not None:
            primary = next(
                (result for role, result in reversed(results) if role == primary_role),
                primary,
            )
        output = (
            dict(primary.output)
            if isinstance(primary.output, Mapping)
            else {"response": primary.output}
        )
        output["calls"] = [
            {
                "role": role,
                "status": result.terminal_status,
                "cost_micro_usd": result.cost_micro_usd,
                "output": result.output,
            }
            for role, result in results
        ]
        output.update(metadata or {})
        execution_results = [result for _, result in results]
        costs = self._merge_costs(execution_results)
        completed = all(
            result.execution_state == "COMPLETED" for result in execution_results
        )
        timed_out = any(
            result.terminal_status == "TIMED_OUT" for result in execution_results
        )
        billing_state = (
            "UNCERTAIN"
            if timed_out or not completed
            else "UNKNOWN"
            if costs.has_unknown()
            else "REPORTED"
        )
        return ExecutionResult(
            config_hash=request.config_hash,
            task_revision=request.task_revision,
            environment_revision=request.environment_revision,
            terminal_status=self._status(execution_results),
            evidence_refs=(request.idempotency_key,) if request.idempotency_key else (),
            cost_breakdown=costs,
            output=output,
            idempotency_key=request.idempotency_key,
            reservation_id=request.reservation_id,
            execution_state="COMPLETED" if completed else "UNCERTAIN",
            billing_state=billing_state,
            verifier_revision=request.verifier_revision,
            config=_safe_config(request.config),
        )

    def _supervisor_worker_calls(
        self, request: ExecutionRequest
    ) -> list[tuple[str, ExecutionResult]]:
        # debt3 narrowing: run() already validated both mappings (isinstance
        # check, ValueError otherwise); the casts are runtime no-ops reflecting
        # that guarantee (no runtime behavior change).
        config = cast(Mapping[str, Any], request.config)
        task = cast(Mapping[str, Any], request.task)
        spec = config["supervisor_worker"]
        commands = spec["commands"]
        worker_command = commands.get("worker", task.get("command"))
        if not isinstance(worker_command, (list, tuple)):
            raise ValueError("supervisor_worker worker command must be an argv array")  # noqa: TRY004
        role_costs = spec.get("role_costs", {})
        role_categories = spec.get("role_categories", {})
        results: list[tuple[str, ExecutionResult]] = []
        supervisor = self._run_call(
            request,
            role="supervisor",
            command=tuple(commands["supervisor"]),
            cost_category=role_categories.get("supervisor", "target_agent"),
            cost_micro_usd=role_costs.get("supervisor"),
            cost_declared=True,
        )
        results.append(("supervisor", supervisor))
        if supervisor.terminal_status == "SUCCEEDED":
            worker = self._run_call(
                request,
                role="worker",
                command=tuple(worker_command),
                cost_category=role_categories.get("worker", "candidate_generation"),
                cost_micro_usd=role_costs.get("worker"),
                cost_declared=True,
            )
            results.append(("worker", worker))
        return results

    @staticmethod
    def _delegation_metadata(
        request: ExecutionRequest, results: list[tuple[str, ExecutionResult]]
    ) -> dict[str, Any]:
        config = cast(Mapping[str, Any], request.config)
        spec = config.get("supervisor_worker", {})
        role_costs = spec.get("role_costs", {})
        return {
            "delegations": [
                {"role": role, "workspace": result.output.get("workspace")}
                for role, result in results
                if role in {"supervisor", "worker"}
            ],
            "role_costs": {
                role: role_costs.get(role) for role in ("supervisor", "worker")
            },
        }

    @staticmethod
    def _has_agents(config: Mapping[str, Any]) -> bool:
        return "agents" in config or config.get("agent_count", 1) > 1

    def _agent_specs(self, request: ExecutionRequest) -> list[dict[str, Any]]:
        config = cast(Mapping[str, Any], request.config)
        task = cast(Mapping[str, Any], request.task)
        configured = config.get("agents")
        if isinstance(configured, (list, tuple)):
            return [dict(agent) for agent in configured]
        count = config.get("agent_count", 1)
        categories = ("candidate_generation", "reflection", "target_agent", "judge")
        return [
            {
                "role": f"agent-{index + 1}",
                "command": task["command"],
                "cost_category": categories[index % len(categories)],
            }
            for index in range(count)
        ]

    def _agent_calls(
        self, request: ExecutionRequest
    ) -> tuple[list[tuple[str, ExecutionResult]], dict[str, Any]]:
        specs = self._agent_specs(request)
        if not specs:
            raise ValueError("at least one agent is required")
        active = 0
        max_active = 0
        lock = threading.Lock()

        def run_one(spec: dict[str, Any]) -> tuple[str, ExecutionResult]:
            nonlocal active, max_active
            with lock:
                active += 1
                max_active = max(max_active, active)
            try:
                result = self._run_call(
                    request,
                    role=spec["role"],
                    command=tuple(spec["command"]),
                    input_text=spec.get("input"),
                    cost_category=spec.get("cost_category", "target_agent"),
                    cost_micro_usd=spec.get("cost_micro_usd"),
                    cost_declared=True,
                )
                return spec["role"], result
            finally:
                with lock:
                    active -= 1

        with ThreadPoolExecutor(max_workers=min(8, len(specs))) as pool:
            results = list(pool.map(run_one, specs))
        workspaces = [result.output.get("workspace") for _, result in results]
        seen: set[str] = set()
        conflicts: list[dict[str, str]] = []
        for (role, _), workspace in zip(results, workspaces):
            if workspace in seen:
                conflicts.append({"role": role, "workspace": str(workspace)})
            seen.add(workspace)
        metadata = {
            "agents": [
                {
                    "role": role,
                    "status": result.terminal_status,
                    "workspace": result.output.get("workspace"),
                    "cost_micro_usd": result.cost_micro_usd,
                }
                for role, result in results
            ],
            "conflicts": conflicts,
            "workspace_isolation": not conflicts,
            "max_concurrency": max_active,
        }
        return results, metadata

    def _run_agents(self, request: ExecutionRequest) -> ExecutionResult:
        results, metadata = self._agent_calls(request)
        primary_role = self._agent_specs(request)[0]["role"]
        return self._composed_result(
            request, results, metadata=metadata, primary_role=primary_role
        )

    @staticmethod
    def _validate_isolated_command(command: tuple[str, ...]) -> None:
        """Keep concurrent artifacts inside each call's fresh workspace."""

        for argument in command[1:]:
            if (
                _ABSOLUTE_PATH.search(argument)
                or _WINDOWS_ABSOLUTE_PATH.search(argument)
                or _PARENT_PATH.search(argument)
            ):
                raise UnsupportedCapability(
                    "parallel/agent commands must use workspace-relative artifact paths"
                )

    def _validate_extended_commands(self, request: ExecutionRequest) -> None:
        config = cast(Mapping[str, Any], request.config)
        req_task = cast(Mapping[str, Any], request.task)
        commands: list[tuple[str, ...]] = []
        supervisor = config.get("supervisor_worker")
        supervisor_enabled = isinstance(supervisor, Mapping) and supervisor.get(
            "enabled", False
        )
        if supervisor_enabled and isinstance(supervisor, Mapping):
            commands.extend(
                tuple(command) for command in supervisor["commands"].values()
            )
        planning = config.get("planning")
        if isinstance(planning, Mapping) and planning.get("enabled", False):
            commands.extend(tuple(command) for command in planning["commands"].values())
        skill = config.get("skill_policy")
        if isinstance(skill, Mapping) and skill.get("enabled", False):
            commands.extend(tuple(command) for command in skill["commands"].values())

        has_steps = self._has_steps(request)
        has_agents = self._has_agents(config)
        configured_agents = isinstance(config.get("agents"), (list, tuple))
        if has_agents and not configured_agents and req_task.get("command") is None:
            raise UnsupportedCapability(
                "task command must be a non-empty argument vector"
            )
        if has_agents:
            agent_specs = self._agent_specs(request)
            for spec in agent_specs:
                self._validate_isolated_command(tuple(spec["command"]))
            commands.extend(tuple(spec["command"]) for spec in agent_specs)
        if has_steps:
            step_specs = self._step_specs(request)
            for spec in step_specs:
                if config.get("execution_mode") == "parallel":
                    self._validate_isolated_command(spec["command"])
            commands.extend(spec["command"] for spec in step_specs)

        # Steps and configured agents supply their own commands.  Generated
        # agents, a missing worker command, planning fallback, memory, and
        # skills can all reach the top-level command and must preflight it.
        main_required = not (
            has_steps
            or (has_agents and configured_agents)
            or (
                supervisor_enabled
                and isinstance(supervisor, Mapping)
                and "worker" in supervisor["commands"]
            )
        )
        main_command = req_task.get("command")
        if main_command is not None and (
            not isinstance(main_command, (list, tuple)) or not main_command
        ):
            raise UnsupportedCapability(
                "task command must be a non-empty argument vector"
            )
        if main_required and main_command is None:
            raise UnsupportedCapability(
                "task command must be a non-empty argument vector"
            )
        if main_command is not None:
            commands.append(tuple(main_command))
        for command in commands:
            task = dict(req_task)
            task["command"] = command
            task.pop("tool_candidates", None)
            task.pop("selected_tool", None)
            self._select_command(task, config)

    @staticmethod
    def _has_steps(request: ExecutionRequest) -> bool:
        config = cast(Mapping[str, Any], request.config)
        task = cast(Mapping[str, Any], request.task)
        return (
            task.get("steps") is not None
            or config.get("execution_mode", "sequential") != "sequential"
        )

    @staticmethod
    def _topological_steps(specs: list[dict[str, Any]]) -> list[str]:
        by_id = {spec["id"]: spec for spec in specs}
        completed: set[str] = set()
        remaining = list(specs)
        order: list[str] = []
        while remaining:
            ready = next(
                (
                    spec
                    for spec in remaining
                    if all(dependency in completed for dependency in spec["depends_on"])
                ),
                None,
            )
            if ready is None:
                raise ValueError("step dependency cycle detected")
            order.append(ready["id"])
            completed.add(ready["id"])
            remaining.remove(ready)
        if set(order) != set(by_id):
            raise ValueError("step dependency graph is invalid")
        return order

    def _step_specs(self, request: ExecutionRequest) -> list[dict[str, Any]]:
        config = cast(Mapping[str, Any], request.config)
        task = cast(Mapping[str, Any], request.task)
        raw_steps = task.get("steps")
        if raw_steps is None:
            raw_steps = [{"id": "main", "command": task.get("command")}]
        if not isinstance(raw_steps, (list, tuple)) or not raw_steps:
            raise ValueError("steps must be a non-empty list")
        specs: list[dict[str, Any]] = []
        ids: set[str] = set()
        for index, raw in enumerate(raw_steps):
            if not isinstance(raw, Mapping):
                raise ValueError("every step must be a mapping")  # noqa: TRY004
            step_id = raw.get("id", f"step-{index + 1}")
            if not isinstance(step_id, str) or not step_id or step_id in ids:
                raise ValueError("step ids must be unique non-empty strings")
            ids.add(step_id)
            command = raw.get("command")
            if (
                not isinstance(command, (list, tuple))
                or not command
                or any(
                    not isinstance(argument, str) or not argument
                    for argument in command
                )
            ):
                raise ValueError(
                    f"step {step_id} command must be a non-empty argv array"
                )
            dependencies = raw.get("depends_on", [])
            if (
                not isinstance(dependencies, (list, tuple))
                or any(
                    not isinstance(dependency, str) or not dependency
                    for dependency in dependencies
                )
                or len(set(dependencies)) != len(dependencies)
            ):
                raise ValueError(
                    f"step {step_id} depends_on must contain unique step ids"
                )
            input_from = raw.get("input_from")
            if input_from is not None and (
                not isinstance(input_from, str) or not input_from
            ):
                raise ValueError(f"step {step_id} input_from must be a step id")
            event = raw.get("event", step_id)
            if not isinstance(event, str) or not event:
                raise ValueError(f"step {step_id} event must be a non-empty string")
            if "input" in raw and not isinstance(raw["input"], str):
                raise ValueError(f"step {step_id} input must be a string")
            if "cost_micro_usd" in raw and (
                isinstance(raw["cost_micro_usd"], bool)
                or not isinstance(raw["cost_micro_usd"], int)
                or raw["cost_micro_usd"] < 0
            ):
                raise ValueError(f"step {step_id} cost_micro_usd must be non-negative")
            if raw.get("cost_category", "target_agent") not in COST_CATEGORIES:
                raise ValueError(f"step {step_id} cost_category is invalid")
            specs.append(
                {
                    "id": step_id,
                    "command": tuple(command),
                    "depends_on": list(dependencies),
                    "input_from": input_from,
                    "input": raw.get("input"),
                    "event": event,
                    "cost_category": raw.get("cost_category", "target_agent"),
                    "cost_micro_usd": raw.get("cost_micro_usd"),
                }
            )
        for spec in specs:
            unknown = set(spec["depends_on"]) - ids
            if unknown:
                raise ValueError(
                    f"step {spec['id']} depends_on references unknown step: {sorted(unknown)}"
                )
            if spec["input_from"] is not None and spec["input_from"] not in ids:
                raise ValueError(
                    f"step {spec['id']} input_from references unknown step: {spec['input_from']}"
                )
            if (
                config.get("execution_mode") == "parallel"
                and spec["input_from"] is not None
            ):
                raise ValueError("parallel steps cannot use input_from")
            if (
                spec["input_from"] is not None
                and spec["input_from"] not in spec["depends_on"]
            ):
                raise ValueError(
                    f"step {spec['id']} input_from must reference a declared dependency"
                )
        if config.get("execution_mode") == "parallel" and any(
            spec["depends_on"] for spec in specs
        ):
            raise ValueError("parallel steps cannot have dependencies")
        self._topological_steps(specs)
        return specs

    def _run_step(
        self,
        request: ExecutionRequest,
        spec: dict[str, Any],
        completed: Mapping[str, ExecutionResult],
    ) -> ExecutionResult:
        input_text = spec.get("input")
        if spec.get("input_from") is not None:
            previous = completed.get(spec["input_from"])
            if previous is None:
                raise ValueError("input_from dependency has not completed")
            if isinstance(previous.output, Mapping):
                input_text = str(
                    previous.output.get("stdout", previous.output.get("response", ""))
                ).rstrip("\r\n")
            else:
                input_text = str(previous.output)
        return self._run_call(
            request,
            role=spec["id"],
            command=spec["command"],
            input_text=input_text,
            cost_category=spec["cost_category"],
            cost_micro_usd=spec["cost_micro_usd"],
            cost_declared=True,
        )

    @staticmethod
    def _step_metadata(
        specs: list[dict[str, Any]],
        results: list[tuple[str, ExecutionResult]],
        *,
        max_concurrency: int,
        events: list[str] | None = None,
        skipped: list[str] | None = None,
    ) -> dict[str, Any]:
        by_id = {spec["id"]: spec for spec in specs}
        workspaces = [result.output.get("workspace") for _, result in results]
        seen: set[str] = set()
        conflicts: list[dict[str, str]] = []
        for (role, _), workspace in zip(results, workspaces):
            if workspace in seen:
                conflicts.append({"role": role, "workspace": str(workspace)})
            seen.add(workspace)
        metadata: dict[str, Any] = {
            "order": [role for role, _ in results],
            "steps": [
                {
                    "id": role,
                    "depends_on": by_id[role]["depends_on"],
                    "status": result.terminal_status,
                    "workspace": result.output.get("workspace"),
                }
                for role, result in results
            ],
            "conflicts": conflicts,
            "workspace_isolation": not conflicts,
            "max_concurrency": max_concurrency,
            "skipped": skipped or [],
        }
        if events is not None:
            metadata["events"] = events
        return metadata

    def _run_steps(self, request: ExecutionRequest) -> ExecutionResult:
        config = cast(Mapping[str, Any], request.config)
        task = cast(Mapping[str, Any], request.task)
        specs = self._step_specs(request)
        mode = config.get("execution_mode", "sequential")
        results: list[tuple[str, ExecutionResult]] = []
        completed: dict[str, ExecutionResult] = {}
        skipped: list[str] = []
        events: list[str] | None = None
        max_concurrency = 1
        if mode == "parallel":
            active = 0
            lock = threading.Lock()

            def run_parallel(spec: dict[str, Any]) -> tuple[str, ExecutionResult]:
                nonlocal active, max_concurrency
                with lock:
                    active += 1
                    max_concurrency = max(max_concurrency, active)
                try:
                    return spec["id"], self._run_step(request, spec, completed)
                finally:
                    with lock:
                        active -= 1

            with ThreadPoolExecutor(max_workers=min(8, len(specs))) as pool:
                results = list(pool.map(run_parallel, specs))
            completed = dict(results)
        elif mode == "event_driven":
            raw_events = task.get("events")
            if raw_events is not None and (
                not isinstance(raw_events, (list, tuple))
                or any(not isinstance(event, str) or not event for event in raw_events)
            ):
                raise ValueError("task.events must be a list of non-empty strings")
            external_events = set(raw_events or [])
            fired: set[str] = set()
            events = []
            remaining = list(specs)
            while remaining:
                ready = next(
                    (
                        spec
                        for spec in remaining
                        if all(
                            dependency in completed for dependency in spec["depends_on"]
                        )
                        and (
                            not external_events
                            or spec["event"] in external_events
                            or spec["event"] in fired
                        )
                    ),
                    None,
                )
                if ready is None:
                    if any(
                        result.terminal_status != "SUCCEEDED"
                        for result in completed.values()
                    ):
                        skipped = [spec["id"] for spec in remaining]
                        break
                    raise ValueError("event-driven steps have no triggered path")
                result = self._run_step(request, ready, completed)
                results.append((ready["id"], result))
                completed[ready["id"]] = result
                remaining.remove(ready)
                fired.add(ready["event"])
                fired.add(ready["id"])
                events.append(ready["event"])
                if result.terminal_status != "SUCCEEDED":
                    skipped = [spec["id"] for spec in remaining]
                    break
        else:
            order = self._topological_steps(specs)
            by_id = {spec["id"]: spec for spec in specs}
            for step_id in order:
                spec = by_id[step_id]
                if any(
                    completed.get(dependency) is None
                    or completed[dependency].terminal_status != "SUCCEEDED"
                    for dependency in spec["depends_on"]
                ):
                    skipped = [
                        item["id"] for item in specs if item["id"] not in completed
                    ]
                    break
                result = self._run_step(request, spec, completed)
                results.append((step_id, result))
                completed[step_id] = result
                if result.terminal_status != "SUCCEEDED":
                    skipped = [
                        item["id"] for item in specs if item["id"] not in completed
                    ]
                    break
        metadata = self._step_metadata(
            specs,
            results,
            max_concurrency=max_concurrency,
            events=events,
            skipped=skipped,
        )
        primary_role = results[0][0] if mode == "parallel" else results[-1][0]
        return self._composed_result(
            request, results, metadata=metadata, primary_role=primary_role
        )

    def _primary_calls(
        self, request: ExecutionRequest
    ) -> list[tuple[str, ExecutionResult]]:
        config = cast(Mapping[str, Any], request.config)
        task = cast(Mapping[str, Any], request.task)
        if self._has_agents(config):
            results, _ = self._agent_calls(request)
            return results
        supervisor = config.get("supervisor_worker")
        if isinstance(supervisor, Mapping) and supervisor.get("enabled", False):
            return self._supervisor_worker_calls(request)
        main = self._run_call(
            request,
            role="main",
            command=tuple(task["command"]),
        )
        return [("main", main)]

    def _run_supervisor_worker(self, request: ExecutionRequest) -> ExecutionResult:
        results = self._primary_calls(request)
        return self._composed_result(
            request,
            results,
            metadata=self._delegation_metadata(request, results),
            primary_role="worker",
        )

    def _run_planning(self, request: ExecutionRequest) -> ExecutionResult:
        config = cast(Mapping[str, Any], request.config)
        spec = config["planning"]
        commands = spec["commands"]
        role_costs = spec.get("role_costs", {})
        role_categories = spec.get("role_categories", {})
        planner = self._run_call(
            request,
            role="planner",
            command=tuple(commands["planner"]),
            cost_category=role_categories.get("planner", "candidate_generation"),
            cost_micro_usd=role_costs.get("planner"),
            cost_declared=True,
        )
        results: list[tuple[str, ExecutionResult]] = [("planner", planner)]
        replan_calls = 0
        if planner.terminal_status == "SUCCEEDED":
            primary_results = self._primary_calls(request)
            results.extend(primary_results)
            timed_out = any(
                result.terminal_status == "TIMED_OUT" for _, result in primary_results
            )
            failed = any(
                result.terminal_status == "FAILED" for _, result in primary_results
            )
            conditions = set(spec.get("replan_on", []))
            should_replan = not timed_out and (
                "always" in conditions or ("failed" in conditions and failed)
            )
            if should_replan:
                replan = self._run_call(
                    request,
                    role="replan",
                    command=tuple(commands["replan"]),
                    cost_category=role_categories.get("replan", "reflection"),
                    cost_micro_usd=role_costs.get("replan"),
                    cost_declared=True,
                )
                results.append(("replan", replan))
                replan_calls = 1
        metadata: dict[str, Any] = {
            "planning": {
                "planner_calls": 1,
                "replan_calls": replan_calls,
                "replan_on": list(spec.get("replan_on", [])),
            }
        }
        supervisor = config.get("supervisor_worker")
        if isinstance(supervisor, Mapping) and supervisor.get("enabled", False):
            metadata.update(self._delegation_metadata(request, results))
        return self._composed_result(
            request,
            results,
            metadata=metadata,
            primary_role="worker"
            if isinstance(supervisor, Mapping) and supervisor.get("enabled", False)
            else "main",
        )

    def _skill_specs(self, request: ExecutionRequest) -> list[dict[str, Any]]:
        config = cast(Mapping[str, Any], request.config)
        policy = config["skill_policy"]
        specs: list[dict[str, Any]] = []
        for reference in policy["skills"]:
            trigger = policy["trigger_conditions"][reference]
            for key, value in trigger.items():
                if not isinstance(value, str) or not value:
                    raise ValueError(
                        f"skill {reference} trigger {key} must be a non-empty string"
                    )
            specs.append(
                {
                    "reference": reference,
                    "command": tuple(policy["commands"][reference]),
                    "trigger": dict(trigger),
                    "cost_category": policy.get("role_categories", {}).get(
                        reference, "candidate_generation"
                    ),
                    "cost_micro_usd": policy.get("role_costs", {}).get(reference),
                }
            )
        return specs

    @staticmethod
    def _skill_triggered(spec: Mapping[str, Any], task: Mapping[str, Any]) -> bool:
        trigger = spec["trigger"]
        return all(
            (key == "input_contains" and value in str(task.get("input", "")))
            or (key == "split" and task.get("split") == value)
            or (key == "event" and task.get("event") == value)
            for key, value in trigger.items()
        )

    def _run_with_skills(self, request: ExecutionRequest) -> ExecutionResult:
        config = cast(Mapping[str, Any], request.config)
        task = cast(Mapping[str, Any], request.task)
        policy = config.get("skill_policy")
        if not isinstance(policy, Mapping) or not policy.get("enabled", False):
            return self._run_enabled(request)
        specs = self._skill_specs(request)
        results: list[tuple[str, ExecutionResult]] = []
        records: list[dict[str, Any]] = []
        false_triggers: list[str] = []
        failed = False
        for spec in specs:
            reference = spec["reference"]
            triggered = self._skill_triggered(spec, task)
            if not triggered:
                false_triggers.append(reference)
                records.append(
                    {
                        "skill": reference,
                        "triggered": False,
                        "status": "NOT_TRIGGERED",
                        "workspace": None,
                        "cost_micro_usd": None,
                    }
                )
                continue
            if failed:
                records.append(
                    {
                        "skill": reference,
                        "triggered": True,
                        "status": "SKIPPED",
                        "workspace": None,
                        "cost_micro_usd": None,
                    }
                )
                continue
            result = self._run_call(
                request,
                role=reference,
                command=spec["command"],
                cost_category=spec["cost_category"],
                cost_micro_usd=spec["cost_micro_usd"],
                cost_declared=True,
            )
            results.append((reference, result))
            failed = result.terminal_status != "SUCCEEDED"
            records.append(
                {
                    "skill": reference,
                    "triggered": True,
                    "status": result.terminal_status,
                    "workspace": result.output.get("workspace"),
                    "cost_micro_usd": result.cost_micro_usd,
                }
            )
        if not failed:
            main = self._run_enabled(request)
            results.append(("main", main))
        return self._composed_result(
            request,
            results,
            metadata={"skills": records, "false_triggers": false_triggers},
            primary_role="main",
        )

    def _run_enabled(self, request: ExecutionRequest) -> ExecutionResult:
        config = cast(Mapping[str, Any], request.config)
        if self._has_steps(request):
            return self._run_steps(request)
        planning = config.get("planning")
        if isinstance(planning, Mapping) and planning.get("enabled", False):
            return self._run_planning(request)
        if self._has_agents(config):
            return self._run_agents(request)
        supervisor = config.get("supervisor_worker")
        if isinstance(supervisor, Mapping) and supervisor.get("enabled", False):
            return self._run_supervisor_worker(request)
        return super().run(request)

    def _run_with_memory(self, request: ExecutionRequest) -> ExecutionResult:
        config = cast(Mapping[str, Any], request.config)
        task = cast(Mapping[str, Any], request.task)
        spec = config["memory_policy"]
        allowed_splits = set(spec["allowed_splits"])
        task_split = task.get("split")
        if task_split not in allowed_splits or task_split == "test":
            raise ValueError(f"memory split is not allowed: {task_split}")
        with self._memory_lock:
            memory = LocalMemory(allowed_splits, self.workspace_root / ".memory.json")
            saved: list[str] = []
            save = spec.get("save")
            if isinstance(save, Mapping):
                split = save.get("split", task_split)
                memory.save(save["key"], save["value"], split)
                saved.append(save["key"])
            matches: list[dict[str, str]] = []
            if "search" in spec:
                matches = memory.search(spec["search"], cast(str, task_split))
            forgotten: list[str] = []
            for key in spec.get("forget", []):
                if memory.forget(key, cast(str, task_split)):
                    forgotten.append(key)
        for entry in matches:
            validate_memory_entry(entry["key"], entry["value"])
        context = "\n".join(
            f"memory[{entry['key']}]: {entry['value']}" for entry in matches
        )
        input_text = str(task.get("input", ""))
        if context:
            input_text = f"{input_text}\n{context}" if input_text else context
        memory_request = replace(request, task={**task, "input": input_text})
        result = self._run_with_skills(memory_request)
        output = (
            dict(result.output)
            if isinstance(result.output, Mapping)
            else {"response": result.output}
        )
        output["memory"] = {
            "split": task_split,
            "saved": saved,
            "matches": matches,
            "forgotten": forgotten,
        }
        return replace(result, output=output)

    def run(self, request: ExecutionRequest) -> ExecutionResult:
        if not isinstance(request.task, Mapping) or not isinstance(
            request.config, Mapping
        ):
            raise ValueError("local harness requires request.task and request.config")  # noqa: TRY004
        self._validate_config(request.config)
        extended = self._has_steps(request) or self._has_agents(request.config)
        for surface in (
            "supervisor_worker",
            "planning",
            "memory_policy",
            "skill_policy",
        ):
            value = request.config.get(surface)
            extended = extended or (
                isinstance(value, Mapping) and value.get("enabled", False)
            )
        if extended:
            self._validate_extended_commands(request)
        if self._has_steps(request):
            self._step_specs(request)
            planning = request.config.get("planning")
            supervisor = request.config.get("supervisor_worker")
            if (
                (isinstance(planning, Mapping) and planning.get("enabled", False))
                or (
                    isinstance(supervisor, Mapping) and supervisor.get("enabled", False)
                )
                or self._has_agents(request.config)
            ):
                raise UnsupportedCapability(
                    "step execution cannot be combined with another orchestration surface"
                )
        memory = request.config.get("memory_policy")
        if isinstance(memory, Mapping) and memory.get("enabled", False):
            return self._run_with_memory(request)
        return self._run_with_skills(request)
