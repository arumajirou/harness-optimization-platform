from __future__ import annotations

import sys
from pathlib import Path

from optimizer_platform.contracts.execution import ExecutionRequest
from optimizer_platform.integrations.sandboxes.local import LocalSandboxRunner


def _request(
    command: tuple[str, ...], config: dict, task_extra: dict | None = None
) -> ExecutionRequest:
    task = {
        "task_id": "t1",
        "revision": "r1",
        "split": "validation",
        "input": "hello world",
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


def test_tool_priority_selects_an_allowed_candidate_command(tmp_path) -> None:
    first: tuple[str, ...] = (
        sys.executable,
        "-c",
        "from pathlib import Path; Path('selected.txt').write_text('first')",
    )
    second: tuple[str, ...] = (
        sys.executable,
        "-c",
        "from pathlib import Path; Path('selected.txt').write_text('second')",
    )
    runner = LocalSandboxRunner(tmp_path, allowed_commands={first, second})

    result = runner.run(
        _request(
            first,
            {
                "tool_policy": {
                    "allowed_tools": ["tool-a", "tool-b"],
                    "priority": ["tool-b", "tool-a"],
                }
            },
            {"tool_candidates": {"tool-a": first, "tool-b": second}},
        )
    )

    workspace = Path(result.output["workspace"])
    assert result.output["selected_tool"] == "tool-b"
    assert (workspace / "selected.txt").read_text() == "second"


def test_tool_priority_skips_tools_outside_allowlist(tmp_path) -> None:
    first: tuple[str, ...] = (
        sys.executable,
        "-c",
        "from pathlib import Path; Path('selected.txt').write_text('first')",
    )
    second: tuple[str, ...] = (
        sys.executable,
        "-c",
        "from pathlib import Path; Path('selected.txt').write_text('second')",
    )
    runner = LocalSandboxRunner(tmp_path, allowed_commands={first, second})

    result = runner.run(
        _request(
            first,
            {
                "tool_policy": {
                    "allowed_tools": ["tool-a"],
                    "priority": ["tool-b", "tool-a"],
                }
            },
            {"tool_candidates": {"tool-a": first, "tool-b": second}},
        )
    )

    assert result.output["selected_tool"] == "tool-a"
    assert (Path(result.output["workspace"]) / "selected.txt").read_text() == "first"


def test_context_policy_composes_history_related_files_and_reports_compression(
    tmp_path,
) -> None:
    command: tuple[str, ...] = (
        sys.executable,
        "-c",
        "from pathlib import Path; Path('output.txt').write_text(Path('input.txt').read_text())",
    )
    runner = LocalSandboxRunner(tmp_path, allowed_commands={command})

    result = runner.run(
        _request(
            command,
            {"context_policy": {"include_history": True, "compress": True}},
            {
                "input": "hello   world",
                "history": "previous   context",
                "related_files": ["related   file"],
            },
        )
    )

    workspace = Path(result.output["workspace"])
    assert (
        workspace / "input.txt"
    ).read_text() == "hello world previous context related file"
    assert result.output["context_compressed"] is True
    assert result.output["context_chars_before"] > result.output["context_chars_after"]


def test_diff_policy_can_revert_violations_and_protected_input(tmp_path) -> None:
    command: tuple[str, ...] = (
        sys.executable,
        "-c",
        "from pathlib import Path; Path('output.txt').write_text('ok'); Path('forbidden.txt').write_text('bad'); Path('input.txt').write_text('tampered')",
    )
    runner = LocalSandboxRunner(tmp_path, allowed_commands={command})

    result = runner.run(
        _request(
            command,
            {
                "diff_policy": {
                    "allowed_paths": ["output.txt"],
                    "revert_on_failure": True,
                }
            },
        )
    )

    workspace = Path(result.output["workspace"])
    assert result.terminal_status == "FAILED"
    assert result.output["diff_violations"] == ["forbidden.txt", "input.txt"]
    assert result.output["diff_reverted"] == ["forbidden.txt", "input.txt"]
    assert not (workspace / "forbidden.txt").exists()
    assert (workspace / "input.txt").read_text() == "hello world"
