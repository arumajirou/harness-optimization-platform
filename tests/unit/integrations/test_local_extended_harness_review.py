from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from optimizer_platform.contracts.capabilities import UnsupportedCapability
from optimizer_platform.contracts.execution import ExecutionRequest
from optimizer_platform.contracts.harness import validate_harness_config
from optimizer_platform.integrations.sandboxes.local import LocalSandboxRunner
from optimizer_platform.integrations.sandboxes.local_harness import LocalHarnessExecutor
from optimizer_platform.modules.execution.memory import LocalMemory


def _command(role: str, log: Path | str) -> tuple[str, ...]:
    return (
        sys.executable,
        "-c",
        (
            "import sys; from pathlib import Path; "
            "p=Path(sys.argv[1]); p.open('a').write(sys.argv[2]+'\\n'); print(sys.argv[2])"
        ),
        str(log),
        role,
    )


def _request(
    command: tuple[str, ...] | None, config: dict, task_extra: dict | None = None
) -> ExecutionRequest:
    task = {
        "task_id": "t1",
        "revision": "r1",
        "split": "validation",
        "input": "hello",
        "command": command,
        "verifier_ref": "score",
        "environment_digest": "env-1",
    }
    task.update(task_extra or {})
    return ExecutionRequest(
        config_hash="c" * 64,
        task_revision="r1",
        environment_revision="env-1",
        idempotency_key="key-1",
        config=config,
        task=task,
    )


@pytest.mark.parametrize(
    "value",
    [
        '{"api_key":"do-not-store"}',
        '"password": "do-not-store"',
        "Authorization: Bearer do-not-store",
        "Bearer do-not-store",
        "-----BEGIN PRIVATE KEY-----",
    ],
)
def test_memory_rejects_structured_secret_values(value: str) -> None:
    memory = LocalMemory({"validation"})
    with pytest.raises(ValueError, match="secret"):
        memory.save("safe", value, "validation")
    assert memory.search("safe", "validation") == []


def test_memory_load_rejects_secret_before_context_execution(tmp_path) -> None:
    workspace_root = tmp_path / "workspaces"
    workspace_root.mkdir()
    (workspace_root / ".memory.json").write_text(
        json.dumps(
            {"safe": {"value": '{"api_key":"do-not-store"}', "split": "validation"}}
        ),
        encoding="utf-8",
    )
    log = tmp_path / "main.log"
    command = _command("main", log)
    runner = LocalHarnessExecutor(workspace_root, allowed_commands={command})
    with pytest.raises(ValueError, match="secret"):
        runner.run(
            _request(
                command,
                {
                    "memory_policy": {
                        "enabled": True,
                        "allowed_splits": ["validation"],
                        "search": "safe",
                    }
                },
            )
        )
    assert not log.exists()
    assert not list(workspace_root.glob("t1-*"))


@pytest.mark.parametrize("filename", ["shared.log", "shared.db"])
def test_parallel_shared_absolute_artifact_is_rejected_before_workspace(
    tmp_path, filename: str
) -> None:
    shared = tmp_path / filename
    first = _command("a", shared)
    second = _command("b", shared)
    workspace_root = tmp_path / "workspaces"
    runner = LocalHarnessExecutor(workspace_root, allowed_commands={first, second})
    with pytest.raises(UnsupportedCapability, match="workspace-relative"):
        runner.run(
            _request(
                first,
                {"execution_mode": "parallel"},
                {
                    "steps": [
                        {"id": "a", "command": first},
                        {"id": "b", "command": second},
                    ]
                },
            )
        )
    assert not workspace_root.exists()


def test_agent_shared_absolute_artifact_is_rejected_before_workspace(tmp_path) -> None:
    shared = tmp_path / "agents.db"
    first = _command("a", shared)
    second = _command("b", shared)
    workspace_root = tmp_path / "workspaces"
    runner = LocalHarnessExecutor(workspace_root, allowed_commands={first, second})
    config = {
        "agent_count": 2,
        "agents": [
            {"role": "a", "command": first},
            {"role": "b", "command": second},
        ],
    }
    with pytest.raises(UnsupportedCapability, match="workspace-relative"):
        runner.run(_request(first, config))
    assert not workspace_root.exists()


def test_parallel_steps_use_workspace_relative_artifacts(tmp_path) -> None:
    first = _command("a", "artifacts.log")
    second = _command("b", "artifacts.log")
    runner = LocalHarnessExecutor(
        tmp_path / "workspaces", allowed_commands={first, second}
    )
    result = runner.run(
        _request(
            first,
            {"execution_mode": "parallel"},
            {"steps": [{"id": "a", "command": first}, {"id": "b", "command": second}]},
        )
    )
    workspaces = [Path(call["output"]["workspace"]) for call in result.output["calls"]]
    assert len(set(workspaces)) == 2
    assert (workspaces[0] / "artifacts.log").read_text().splitlines() == ["a"]
    assert (workspaces[1] / "artifacts.log").read_text().splitlines() == ["b"]


@pytest.mark.parametrize(
    "reference",
    [
        "skill-a@latest",
        "skill-a@LATEST",
        "skill-a@latest ",
        "skill-a@main",
        "skill-a@MASTER",
        "skill-a@1.0.0 ",
        " skill-a@1.0.0",
    ],
)
def test_skill_contract_rejects_mutable_or_whitespace_references(
    reference: str,
) -> None:
    with pytest.raises(ValueError, match="version"):
        validate_harness_config({"skill_policy": {"skills": [reference]}})


def test_executor_reuses_fixed_version_validation(tmp_path) -> None:
    command = _command("main", tmp_path / "main.log")
    workspace_root = tmp_path / "workspaces"
    runner = LocalHarnessExecutor(workspace_root, allowed_commands={command})
    reference = "skill-a@latest "
    with pytest.raises(ValueError, match="version"):
        runner.run(
            _request(
                command,
                {
                    "skill_policy": {
                        "enabled": True,
                        "skills": [reference],
                        "commands": {reference: command},
                        "trigger_conditions": {reference: {"input_contains": "go"}},
                    }
                },
            )
        )
    assert not workspace_root.exists()


def test_memory_preflight_requires_main_command_before_save(tmp_path) -> None:
    command = _command("main", tmp_path / "main.log")
    workspace_root = tmp_path / "workspaces"
    runner = LocalHarnessExecutor(workspace_root, allowed_commands={command})
    with pytest.raises(UnsupportedCapability, match="command"):
        runner.run(
            _request(
                None,
                {
                    "memory_policy": {
                        "enabled": True,
                        "allowed_splits": ["validation"],
                        "save": {"key": "preference", "value": "concise"},
                    }
                },
            )
        )
    assert not workspace_root.exists()


def test_skill_preflight_requires_main_command_before_execution(tmp_path) -> None:
    skill = _command("skill", tmp_path / "skill.log")
    workspace_root = tmp_path / "workspaces"
    runner = LocalHarnessExecutor(workspace_root, allowed_commands={skill})
    reference = "skill-a@1.0.0"
    with pytest.raises(UnsupportedCapability, match="command"):
        runner.run(
            _request(
                None,
                {
                    "skill_policy": {
                        "enabled": True,
                        "skills": [reference],
                        "commands": {reference: skill},
                        "trigger_conditions": {reference: {"input_contains": "go"}},
                    }
                },
                {"input": "go"},
            )
        )
    assert not workspace_root.exists()
    assert not (tmp_path / "skill.log").exists()


def test_unpriced_declared_role_cost_remains_unknown(tmp_path) -> None:
    supervisor = _command("supervisor", tmp_path / "roles.log")
    worker = _command("worker", tmp_path / "roles.log")
    runner = LocalHarnessExecutor(
        tmp_path / "workspaces",
        allowed_commands={supervisor, worker},
        local_compute_rate_micro_usd_per_second=0,
    )
    result = runner.run(
        _request(
            worker,
            {
                "supervisor_worker": {
                    "enabled": True,
                    "commands": {"supervisor": supervisor, "worker": worker},
                    "role_categories": {
                        "supervisor": "target_agent",
                        "worker": "candidate_generation",
                    },
                    "role_costs": {"worker": 200},
                }
            },
        )
    )
    assert result.cost_breakdown.target_agent is None
    assert result.cost_micro_usd is None
    assert result.billing_state == "UNKNOWN"


def test_nested_tool_candidates_cannot_replace_explicit_role_command(tmp_path) -> None:
    log = tmp_path / "nested.log"
    supervisor = _command("supervisor", log)
    worker = _command("worker", log)
    candidate = _command("candidate", log)
    runner = LocalHarnessExecutor(
        tmp_path / "workspaces",
        allowed_commands={supervisor, worker, candidate},
    )
    result = runner.run(
        _request(
            worker,
            {
                "supervisor_worker": {
                    "enabled": True,
                    "commands": {"supervisor": supervisor, "worker": worker},
                }
            },
            {
                "tool_candidates": {"candidate": candidate},
                "selected_tool": "candidate",
            },
        )
    )
    assert log.read_text().splitlines() == ["supervisor", "worker"]
    assert [call["output"]["command"][-1] for call in result.output["calls"]] == [
        "supervisor",
        "worker",
    ]


def test_parallel_input_from_requires_declared_dependency(tmp_path) -> None:
    command = _command("step", "steps.log")
    workspace_root = tmp_path / "workspaces"
    runner = LocalHarnessExecutor(workspace_root, allowed_commands={command})
    with pytest.raises(ValueError, match="input_from"):
        runner.run(
            _request(
                command,
                {"execution_mode": "parallel"},
                {
                    "steps": [
                        {"id": "a", "command": command},
                        {"id": "b", "command": command, "input_from": "a"},
                    ]
                },
            )
        )
    assert not workspace_root.exists()


def test_low_level_runner_rejects_single_agents_surface(tmp_path) -> None:
    command = _command("main", tmp_path / "main.log")
    workspace_root = tmp_path / "workspaces"
    runner = LocalSandboxRunner(workspace_root, allowed_commands={command})
    with pytest.raises(UnsupportedCapability):
        runner.run(
            _request(
                command,
                {"agents": [{"role": "only", "command": command}]},
            )
        )
    assert not workspace_root.exists()
