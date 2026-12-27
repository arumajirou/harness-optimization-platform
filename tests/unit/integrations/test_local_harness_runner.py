from __future__ import annotations

import importlib
import os
import signal
import sys
from pathlib import Path

import pytest

from optimizer_platform.contracts.capabilities import UnsupportedCapability
from optimizer_platform.contracts.execution import ExecutionRequest


def _runner_class():
    return importlib.import_module(
        "optimizer_platform.integrations.sandboxes.local"
    ).LocalSandboxRunner


def _request(command: tuple[str, ...], config: dict, tmp_path: Path) -> ExecutionRequest:
    task = {
        "task_id": "t1",
        "revision": "r1",
        "split": "validation",
        "input": "hello",
        "command": command,
        "verifier_ref": "score",
        "environment_digest": "env-1",
    }
    return ExecutionRequest(
        config_hash="c" * 64,
        task_revision="r1",
        environment_revision="env-1",
        idempotency_key="key-1",
        config=config,
        task=task,
        verifier_revision="verifier-1",
    )


def test_local_runner_enforces_command_and_tool_allowlists(tmp_path) -> None:
    command = (sys.executable, "-c", "pass")
    runner = _runner_class()(tmp_path, allowed_commands={command})

    with pytest.raises(UnsupportedCapability, match="allowlist"):
        runner.run(_request(command, {"tool_policy": {"allowed_tools": ["other"]}}, tmp_path))
    with pytest.raises(UnsupportedCapability, match="allowlist"):
        runner.run(_request(("not-allowed",), {}, tmp_path))
    assert list(tmp_path.iterdir()) == []


def test_retry_repeats_only_known_nonzero_exit(tmp_path) -> None:
    command = (
        sys.executable,
        "-c",
        "from pathlib import Path; p=Path('count'); n=int(p.read_text()) if p.exists() else 0; p.write_text(str(n+1)); raise SystemExit(1 if n == 0 else 0)",
    )
    runner = _runner_class()(
        tmp_path,
        allowed_commands={command},
        local_compute_rate_micro_usd_per_second=1000,
    )

    result = runner.run(
        _request(
            command,
            {"retry_policy": {"max_attempts": 2, "retry_on_nonzero_exit": True}},
            tmp_path,
        )
    )

    assert result.terminal_status == "SUCCEEDED"
    assert result.output["attempts"] == 2
    assert result.cost_breakdown.retries != "NOT_APPLICABLE"
    assert result.cost_breakdown.total() is not None


def test_timeout_is_not_blindly_retried(tmp_path) -> None:
    command = (sys.executable, "-c", "import time; time.sleep(1)")
    runner = _runner_class()(tmp_path, allowed_commands={command})

    result = runner.run(
        _request(
            command,
            {
                "retry_policy": {"max_attempts": 3, "retry_on_nonzero_exit": True},
                "stop_policy": {"timeout_seconds": 0.01},
            },
            tmp_path,
        )
    )

    assert result.terminal_status == "TIMED_OUT"
    assert result.output["attempts"] == 1
    assert result.output["timed_out"] is True


def test_timeout_cancels_spawned_process_group(tmp_path) -> None:
    pid_path = tmp_path / "child.pid"
    script = (
        "import subprocess,sys,time; "
        "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); "
        "open(sys.argv[1],'w').write(str(p.pid)); time.sleep(60)"
    )
    command = (sys.executable, "-c", script, str(pid_path))
    runner = _runner_class()(tmp_path / "workspaces", allowed_commands={command})

    result = runner.run(
        _request(
            command,
            {"stop_policy": {"timeout_seconds": 0.2}},
            tmp_path,
        )
    )

    assert result.terminal_status == "TIMED_OUT"
    child_pid = int(pid_path.read_text())
    try:
        with pytest.raises(ProcessLookupError):
            os.kill(child_pid, 0)
    finally:
        try:
            os.kill(child_pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def test_context_limit_and_diff_scope_are_enforced(tmp_path) -> None:
    command = (
        sys.executable,
        "-c",
        "from pathlib import Path; Path('output.txt').write_text('ok'); Path('forbidden.txt').write_text('bad')",
    )
    runner = _runner_class()(tmp_path, allowed_commands={command})

    result = runner.run(
        _request(
            command,
            {
                "context_policy": {"max_chars": 2},
                "diff_policy": {"allowed_paths": ["output.txt"]},
            },
            tmp_path,
        )
    )

    workspace = Path(result.output["workspace"])
    assert (workspace / "input.txt").read_text() == "he"
    assert result.terminal_status == "FAILED"
    assert result.output["diff_violations"] == ["forbidden.txt"]
    assert result.output["context_truncated"] is True


@pytest.mark.parametrize(
    "config",
    [
        {"memory_policy": {"enabled": True, "allowed_splits": ["test"]}},
        {"workspace_profile": "docker"},
        {"execution_mode": "parallel"},
        {"supervisor_worker": {"enabled": True}},
        {"agent_count": 2},
        {"security_controls": ["disable_secret_protection"]},
    ],
)
def test_unsafe_or_unverified_surface_is_rejected_before_workspace_creation(
    tmp_path, config
) -> None:
    command = (sys.executable, "-c", "pass")
    runner = _runner_class()(tmp_path, allowed_commands={command})

    with pytest.raises((ValueError, UnsupportedCapability)):
        runner.run(_request(command, config, tmp_path))
    assert list(tmp_path.iterdir()) == []


def test_output_is_redacted_and_local_cost_is_explicit(tmp_path) -> None:
    command = (
        sys.executable,
        "-c",
        "print('token=secret-value'); print('password=another-secret')",
    )
    runner = _runner_class()(
        tmp_path,
        allowed_commands={command},
        local_compute_rate_micro_usd_per_second=1000,
    )

    result = runner.run(_request(command, {"api_key": "config-secret"}, tmp_path))

    assert "secret-value" not in result.output["stdout"]
    assert "another-secret" not in result.output["stdout"]
    assert "[REDACTED]" in result.output["stdout"]
    assert "config-secret" not in str(result.config)
    assert result.cost_breakdown.total() is not None
    assert result.verifier_revision == "verifier-1"
    assert result.config["api_key"] == "[REDACTED]"
