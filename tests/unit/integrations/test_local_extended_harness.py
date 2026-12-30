from __future__ import annotations

import sys
from pathlib import Path

import pytest

from optimizer_platform.contracts.capabilities import UnsupportedCapability
from optimizer_platform.contracts.execution import ExecutionRequest
from optimizer_platform.integrations.sandboxes.local_harness import LocalHarnessExecutor
from optimizer_platform.modules.execution.memory import LocalMemory


def _command(role: str, log: Path) -> tuple[str, ...]:
    return (
        sys.executable,
        "-c",
        (
            "import sys; from pathlib import Path; "
            "p=Path(sys.argv[1]); p.open('a').write(sys.argv[2]+'\\n'); "
            "print(sys.argv[2])"
        ),
        str(log),
        role,
    )


def _slow_command(role: str, log: Path) -> tuple[str, ...]:
    return (
        sys.executable,
        "-c",
        (
            "import sys,time; from pathlib import Path; "
            "time.sleep(0.2); p=Path(sys.argv[1]); p.open('a').write(sys.argv[2]+'\\n'); "
            "print(sys.argv[2])"
        ),
        str(log),
        role,
    )


def _step_command(step_id: str, log: Path) -> tuple[str, ...]:
    return (
        sys.executable,
        "-c",
        (
            "import sys; from pathlib import Path; "
            "text=Path('input.txt').read_text(); "
            "p=Path(sys.argv[1]); p.open('a').write(sys.argv[2]+':'+text+'\\n'); "
            "print(sys.argv[2])"
        ),
        str(log),
        step_id,
    )


def _request(
    command: tuple[str, ...], config: dict, task_extra: dict | None = None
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
        verifier_revision="verifier-1",
    )


def test_supervisor_worker_delegates_in_order_with_role_costs(tmp_path) -> None:
    log = tmp_path / "delegation.log"
    supervisor = _command("supervisor", log)
    worker = _command("worker", log)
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
                    "roles": ["supervisor", "worker"],
                    "commands": {"supervisor": supervisor, "worker": worker},
                    "role_costs": {"supervisor": 100, "worker": 200},
                    "role_categories": {
                        "supervisor": "target_agent",
                        "worker": "candidate_generation",
                    },
                }
            },
        )
    )

    assert result.terminal_status == "SUCCEEDED"
    assert log.read_text().splitlines() == ["supervisor", "worker"]
    assert [call["role"] for call in result.output["calls"]] == ["supervisor", "worker"]
    workspaces = [call["output"]["workspace"] for call in result.output["calls"]]
    assert len(set(workspaces)) == 2
    assert result.cost_breakdown.target_agent == 100
    assert result.cost_breakdown.candidate_generation == 200
    assert result.cost_breakdown.local_compute == 0
    assert result.cost_micro_usd == 300


def test_planning_and_failure_replan_are_counted_without_timeout_retry(
    tmp_path,
) -> None:
    log = tmp_path / "planning.log"
    planner = _command("planner", log)
    replan = _command("replan", log)
    failing = (sys.executable, "-c", "raise SystemExit(1)")
    sleeping = (sys.executable, "-c", "import time; time.sleep(1)")
    runner = LocalHarnessExecutor(
        tmp_path / "workspaces",
        allowed_commands={planner, replan, failing, sleeping},
        local_compute_rate_micro_usd_per_second=0,
    )
    config = {
        "planning": {
            "enabled": True,
            "commands": {"planner": planner, "replan": replan},
            "role_costs": {"planner": 10, "replan": 20},
            "role_categories": {
                "planner": "candidate_generation",
                "replan": "reflection",
            },
            "replan_on": ["failed"],
        }
    }

    failed = runner.run(_request(failing, config))

    assert failed.terminal_status == "FAILED"
    assert [call["role"] for call in failed.output["calls"]] == [
        "planner",
        "main",
        "replan",
    ]
    assert failed.output["planning"]["planner_calls"] == 1
    assert failed.output["planning"]["replan_calls"] == 1
    assert failed.cost_breakdown.candidate_generation == 10
    assert failed.cost_breakdown.reflection == 20
    assert failed.cost_micro_usd == 30

    log.write_text("")
    timed_out = runner.run(
        _request(
            sleeping,
            {**config, "stop_policy": {"timeout_seconds": 0.2}},
        )
    )

    assert timed_out.terminal_status == "TIMED_OUT"
    assert [call["role"] for call in timed_out.output["calls"]] == ["planner", "main"]
    assert timed_out.output["planning"]["replan_calls"] == 0
    assert log.read_text().splitlines() == ["planner"]


def test_local_memory_save_search_forget_and_secret_guard() -> None:
    memory = LocalMemory({"validation"})
    memory.save("preference", "concise", "validation")
    assert memory.search("pref", "validation") == [
        {"key": "preference", "value": "concise", "split": "validation"}
    ]
    memory.forget("preference", "validation")
    assert memory.search("pref", "validation") == []

    with pytest.raises(ValueError, match="split"):
        memory.save("hidden", "value", "test")
    with pytest.raises(ValueError, match="secret"):
        memory.save("api_key", "value", "validation")
    with pytest.raises(ValueError, match="secret"):
        memory.save("safe", "token=do-not-store", "validation")


def test_memory_executor_injects_safe_context_and_rejects_test_split(tmp_path) -> None:
    command = (
        sys.executable,
        "-c",
        "from pathlib import Path; Path('output.txt').write_text(Path('input.txt').read_text())",
    )
    runner = LocalHarnessExecutor(
        tmp_path / "workspaces",
        allowed_commands={command},
        local_compute_rate_micro_usd_per_second=0,
    )
    config = {
        "memory_policy": {
            "enabled": True,
            "allowed_splits": ["validation"],
            "save": {"key": "preference", "value": "concise"},
            "search": "pref",
        }
    }

    result = runner.run(_request(command, config))

    assert result.terminal_status == "SUCCEEDED"
    assert result.output["memory"]["saved"] == ["preference"]
    assert result.output["memory"]["matches"] == [
        {"key": "preference", "value": "concise", "split": "validation"}
    ]
    workspace = Path(result.output["workspace"])
    assert "concise" in (workspace / "input.txt").read_text()

    workspaces_before = set((tmp_path / "workspaces").glob("t1-*"))
    with pytest.raises(ValueError, match="split"):
        runner.run(
            _request(
                command,
                config,
                {"split": "test"},
            )
        )
    assert set((tmp_path / "workspaces").glob("t1-*")) == workspaces_before


def test_memory_executor_rejects_secret_before_workspace_creation(tmp_path) -> None:
    command = (sys.executable, "-c", "pass")
    runner = LocalHarnessExecutor(tmp_path / "workspaces", allowed_commands={command})
    with pytest.raises(ValueError, match="secret"):
        runner.run(
            _request(
                command,
                {
                    "memory_policy": {
                        "enabled": True,
                        "allowed_splits": ["validation"],
                        "save": {"key": "safe", "value": "password=do-not-store"},
                    }
                },
            )
        )
    assert not (tmp_path / "workspaces").exists()


def test_multi_agent_roles_costs_concurrency_and_workspace_isolation(tmp_path) -> None:
    log = Path("agents.log")
    worker = _slow_command("worker", log)
    reviewer = _slow_command("reviewer", log)
    runner = LocalHarnessExecutor(
        tmp_path / "workspaces",
        allowed_commands={worker, reviewer},
        local_compute_rate_micro_usd_per_second=0,
    )
    config = {
        "agent_count": 2,
        "agents": [
            {
                "role": "worker",
                "command": worker,
                "cost_micro_usd": 100,
                "cost_category": "candidate_generation",
            },
            {
                "role": "reviewer",
                "command": reviewer,
                "cost_micro_usd": 50,
                "cost_category": "reflection",
            },
        ],
    }

    result = runner.run(_request(worker, config))

    assert result.terminal_status == "SUCCEEDED"
    assert [call["role"] for call in result.output["calls"]] == ["worker", "reviewer"]
    assert result.cost_breakdown.candidate_generation == 100
    assert result.cost_breakdown.reflection == 50
    assert result.cost_micro_usd == 150
    assert result.output["conflicts"] == []
    assert result.output["workspace_isolation"] is True
    assert result.output["max_concurrency"] == 2
    workspaces = [call["output"]["workspace"] for call in result.output["calls"]]
    assert len(set(workspaces)) == 2
    for call, role in zip(result.output["calls"], ("worker", "reviewer")):
        artifact = Path(call["output"]["workspace"]) / "agents.log"
        assert artifact.read_text().splitlines() == [role]


def test_dag_steps_respect_dependencies_and_input_flow(tmp_path) -> None:
    log = tmp_path / "dag.log"
    first = _step_command("a", log)
    second = _step_command("b", log)
    runner = LocalHarnessExecutor(
        tmp_path / "workspaces",
        allowed_commands={first, second},
        local_compute_rate_micro_usd_per_second=0,
    )
    request = _request(
        first,
        {"execution_mode": "dag"},
        {
            "steps": [
                {"id": "a", "command": first},
                {
                    "id": "b",
                    "command": second,
                    "depends_on": ["a"],
                    "input_from": "a",
                },
            ]
        },
    )

    result = runner.run(request)

    assert result.terminal_status == "SUCCEEDED"
    assert result.output["order"] == ["a", "b"]
    assert log.read_text().splitlines() == ["a:hello", "b:a"]
    workspaces = [call["output"]["workspace"] for call in result.output["calls"]]
    assert len(set(workspaces)) == 2


def test_parallel_steps_are_isolated_and_event_steps_fire_in_order(tmp_path) -> None:
    log = Path("parallel.log")
    first = _slow_command("a", log)
    second = _slow_command("b", log)
    runner = LocalHarnessExecutor(
        tmp_path / "workspaces",
        allowed_commands={first, second},
        local_compute_rate_micro_usd_per_second=0,
    )
    parallel = runner.run(
        _request(
            first,
            {"execution_mode": "parallel"},
            {"steps": [{"id": "a", "command": first}, {"id": "b", "command": second}]},
        )
    )
    assert parallel.output["max_concurrency"] == 2
    assert parallel.output["workspace_isolation"] is True
    assert [call["role"] for call in parallel.output["calls"]] == ["a", "b"]
    for call, role in zip(parallel.output["calls"], ("a", "b")):
        artifact = Path(call["output"]["workspace"]) / "parallel.log"
        assert artifact.read_text().splitlines() == [role]

    event_log = tmp_path / "events.log"
    first_event = _step_command("a", event_log)
    second_event = _step_command("b", event_log)
    event_runner = LocalHarnessExecutor(
        tmp_path / "event-workspaces",
        allowed_commands={first_event, second_event},
        local_compute_rate_micro_usd_per_second=0,
    )
    event_result = event_runner.run(
        _request(
            first_event,
            {"execution_mode": "event_driven"},
            {
                "events": ["start"],
                "steps": [
                    {"id": "a", "command": first_event, "event": "start"},
                    {
                        "id": "b",
                        "command": second_event,
                        "event": "a",
                        "depends_on": ["a"],
                    },
                ],
            },
        )
    )
    assert event_result.output["order"] == ["a", "b"]
    assert event_result.output["events"] == ["start", "a"]


def test_invalid_step_graph_is_rejected_before_workspace_creation(tmp_path) -> None:
    command = (sys.executable, "-c", "pass")
    runner = LocalHarnessExecutor(tmp_path / "workspaces", allowed_commands={command})
    with pytest.raises(ValueError, match="depend"):
        runner.run(
            _request(
                command,
                {"execution_mode": "dag"},
                {"steps": [{"id": "a", "command": command, "depends_on": ["missing"]}]},
            )
        )
    assert not (tmp_path / "workspaces").exists()


def test_fixed_version_skill_trigger_and_false_trigger_records(tmp_path) -> None:
    log = tmp_path / "skills.log"
    skill = _command("skill", log)
    main = _command("main", log)
    reference = "skill-a@1.0.0"
    runner = LocalHarnessExecutor(
        tmp_path / "workspaces",
        allowed_commands={skill, main},
        local_compute_rate_micro_usd_per_second=0,
    )
    config = {
        "skill_policy": {
            "enabled": True,
            "skills": [reference],
            "commands": {reference: skill},
            "trigger_conditions": {reference: {"input_contains": "go"}},
            "role_costs": {reference: 30},
            "role_categories": {reference: "candidate_generation"},
        }
    }

    triggered = runner.run(_request(main, config, {"input": "go"}))

    assert triggered.terminal_status == "SUCCEEDED"
    assert [call["role"] for call in triggered.output["calls"]] == [reference, "main"]
    assert triggered.output["skills"][0]["triggered"] is True
    assert triggered.output["false_triggers"] == []
    assert triggered.cost_breakdown.candidate_generation == 30
    assert triggered.cost_micro_usd == 30

    log.write_text("")
    not_triggered = runner.run(_request(main, config, {"input": "stop"}))
    assert [call["role"] for call in not_triggered.output["calls"]] == ["main"]
    assert not_triggered.output["false_triggers"] == [reference]
    assert log.read_text().splitlines() == ["main"]

    with pytest.raises(ValueError, match="version"):
        runner.run(
            _request(
                main,
                {
                    "skill_policy": {
                        "enabled": True,
                        "skills": ["skill-a@latest"],
                        "commands": {"skill-a@latest": skill},
                        "trigger_conditions": {
                            "skill-a@latest": {"input_contains": "go"}
                        },
                    }
                },
            )
        )

    empty_trigger_runner = LocalHarnessExecutor(
        tmp_path / "empty-trigger-workspaces", allowed_commands={skill, main}
    )
    with pytest.raises(ValueError, match="trigger"):
        empty_trigger_runner.run(
            _request(
                main,
                {
                    "skill_policy": {
                        "enabled": True,
                        "skills": [reference],
                        "commands": {reference: skill},
                        "trigger_conditions": {reference: {}},
                    }
                },
            )
        )
    assert not (tmp_path / "empty-trigger-workspaces").exists()


def test_nested_commands_are_allowlisted_before_any_workspace(tmp_path) -> None:
    allowed = _command("supervisor", tmp_path / "nested.log")
    rejected = _command("worker", tmp_path / "nested.log")
    runner = LocalHarnessExecutor(tmp_path / "workspaces", allowed_commands={allowed})
    with pytest.raises(UnsupportedCapability, match="allowlist"):
        runner.run(
            _request(
                rejected,
                {
                    "supervisor_worker": {
                        "enabled": True,
                        "commands": {"supervisor": allowed, "worker": rejected},
                    }
                },
            )
        )
    assert not (tmp_path / "workspaces").exists()
