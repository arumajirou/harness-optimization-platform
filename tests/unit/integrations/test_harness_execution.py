from __future__ import annotations

import sys
from pathlib import Path

import pytest

from optimizer_platform.contracts.execution import ExecutionRequest
from optimizer_platform.integrations.sandboxes.local import LocalSandboxRunner


def _request(command: tuple[str, ...], config: dict, tmp_path) -> ExecutionRequest:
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
    )


def test_retry_repeats_only_known_nonzero_exit(tmp_path) -> None:
    command: tuple[str, ...] = (
        sys.executable,
        "-c",
        "from pathlib import Path; p=Path('count'); n=int(p.read_text()) if p.exists() else 0; p.write_text(str(n+1)); raise SystemExit(1 if n == 0 else 0)",
    )
    runner = LocalSandboxRunner(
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


def test_timeout_is_not_blindly_retried(tmp_path) -> None:
    command: tuple[str, ...] = (sys.executable, "-c", "import time; time.sleep(1)")
    runner = LocalSandboxRunner(tmp_path, allowed_commands={command})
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


def test_context_limit_and_diff_scope_are_enforced(tmp_path) -> None:
    command: tuple[str, ...] = (
        sys.executable,
        "-c",
        "from pathlib import Path; Path('output.txt').write_text('ok'); Path('forbidden.txt').write_text('bad')",
    )
    runner = LocalSandboxRunner(tmp_path, allowed_commands={command})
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


def test_unsafe_memory_policy_is_rejected_before_workspace_creation(tmp_path) -> None:
    command: tuple[str, ...] = (sys.executable, "-c", "pass")
    runner = LocalSandboxRunner(tmp_path, allowed_commands={command})
    with pytest.raises(ValueError, match="test split"):
        runner.run(
            _request(
                command,
                {"memory_policy": {"enabled": True, "allowed_splits": ["test"]}},
                tmp_path,
            )
        )
    assert list(tmp_path.iterdir()) == []
