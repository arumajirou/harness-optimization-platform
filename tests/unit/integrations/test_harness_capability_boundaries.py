from __future__ import annotations

import sys

import pytest

from optimizer_platform.contracts.capabilities import UnsupportedCapability
from optimizer_platform.contracts.execution import ExecutionRequest
from optimizer_platform.integrations.sandboxes.local import LocalSandboxRunner


def _request(command: tuple[str, ...], config: dict) -> ExecutionRequest:
    return ExecutionRequest(
        config_hash="c" * 64,
        task_revision="r1",
        environment_revision="env-1",
        idempotency_key="key-1",
        config=config,
        task={
            "task_id": "t1",
            "revision": "r1",
            "split": "validation",
            "input": "hello",
            "command": command,
            "verifier_ref": "score",
            "environment_digest": "env-1",
        },
    )


@pytest.mark.parametrize(
    "config",
    [
        {"supervisor_worker": {"enabled": True}},
        {"planning": {"enabled": True}},
        {"memory_policy": {"enabled": True}},
        {"agent_count": 2},
        {"execution_mode": "parallel"},
        {"workspace_profile": "docker"},
        {"skill_policy": {"enabled": True, "skills": ["skill-1@1.0.0"]}},
    ],
)
def test_unsupported_executor_surface_is_rejected_before_execution(
    tmp_path, config
) -> None:
    command: tuple[str, ...] = (sys.executable, "-c", "pass")
    runner = LocalSandboxRunner(tmp_path, allowed_commands={command})
    with pytest.raises(UnsupportedCapability):
        runner.run(_request(command, config))
    assert list(tmp_path.iterdir()) == []


def test_tool_policy_allowed_tools_is_enforced(tmp_path) -> None:
    command: tuple[str, ...] = (sys.executable, "-c", "pass")
    runner = LocalSandboxRunner(tmp_path, allowed_commands={command})
    with pytest.raises(UnsupportedCapability):
        runner.run(
            _request(
                command,
                {"tool_policy": {"allowed_tools": ["different-tool"]}},
            )
        )
    assert list(tmp_path.iterdir()) == []
