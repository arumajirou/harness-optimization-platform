import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

SRC = Path(__file__).resolve().parents[3] / "src"
PLUGIN = (
    SRC / "optimizer_platform/integrations/harnesses/opencode_context_guard/plugin.js"
)
LOG = "".join(
    f"2026-12-26T00:00:{i % 60:02d} INFO  poll queue\n" for i in range(200)
) + ("2026-12-26T00:07:00 ERROR task=TASK-481 connection refused\n")
EXIT_CODE = {"type": "text", "text": "Exit code: 1"}
RUN_HOOK = """
const { default: plugin } = await import(process.argv[1])
let hook
await plugin.setup({ tool: { hook: async (name, fn) => { if (name === "execute.after") hook = fn } } })
let input = ""
for await (const chunk of process.stdin) input += chunk
const event = JSON.parse(input)
await hook(event)
console.log(JSON.stringify(event))
"""


def script(path, body):
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)


@pytest.fixture
def call(tmp_path):
    script(tmp_path / "bin" / "rtk", "echo 'Log Summary'")
    link = tmp_path / "plugins" / "context_guard.js"
    link.parent.mkdir()
    link.symlink_to(PLUGIN)
    work = tmp_path / "work"
    work.mkdir()

    def _call(
        content,
        *,
        tool="shell",
        command="run",
        status="completed",
        truncated=False,
        path=None,
    ):
        event = {
            "tool": tool,
            "status": status,
            "input": {"command": command},
            "result": {
                "output": {"exitCode": 1, "truncated": truncated},
                "content": content,
                "metadata": {"exit": 1},
            },
        }
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env |= {
            "PATH": path or f"{tmp_path / 'bin'}:{env['PATH']}",
            "CONTEXT_GUARD_STORE": str(tmp_path / "store"),
        }
        completed = subprocess.run(  # noqa: PLW1510
            [NODE, "--input-type=module", "-e", RUN_HOOK, str(link)],
            input=json.dumps(event),
            capture_output=True,
            text=True,
            env=env,
            cwd=work,
            timeout=60,
        )
        assert completed.returncode == 0, completed.stderr
        after = json.loads(completed.stdout)
        # Only the content may ever change.
        assert {**after, "result": {**after["result"], "content": content}} == event
        return after["result"]["content"]

    return _call


def test_shell_log_is_replaced_and_the_exit_code_part_is_kept(call, tmp_path):
    log, exit_code = call([{"type": "text", "text": LOG}, EXIT_CODE])

    [saved] = (tmp_path / "store").glob("*.raw")
    assert saved.read_text() == LOG
    assert log["text"].startswith("Log Summary\n")
    assert "ERROR task=TASK-481 connection refused" in log["text"]
    assert str(saved) in log["text"]
    assert exit_code == EXIT_CODE


def test_string_content_is_replaced(call):
    assert call(LOG).startswith("Log Summary\n")


@pytest.mark.parametrize("change", [{"tool": "read"}, {"status": "error"}])
def test_other_tools_and_statuses_are_unchanged(call, change):
    assert call(LOG, **change) == LOG


def test_output_already_cut_by_opencode_is_unchanged(call):
    # Its text holds the only pointer to the complete file.
    assert call(LOG, truncated=True) == LOG


@pytest.mark.parametrize(
    "body", ["echo partial; exit 1", "cat >/dev/null; exit 0", None]
)
def test_python_failure_keeps_the_original(call, tmp_path, body):
    broken = tmp_path / "broken"
    broken.mkdir()
    if body:
        script(broken / "python3", body)
    path = f"{broken}:{os.environ['PATH']}" if body else str(broken)

    assert call(LOG, path=path) == LOG


def test_command_that_cannot_be_passed_keeps_the_original(call):
    assert call(LOG, command="printf 'a\0b'") == LOG


def test_reading_a_saved_original_is_unchanged(call, tmp_path):
    call(LOG)
    [saved] = (tmp_path / "store").glob("*.raw")

    assert call(LOG, command=f"cat {saved}") == LOG


def test_modules_in_the_working_directory_are_not_imported(call, tmp_path):
    (tmp_path / "work" / "argparse.py").write_text("raise SystemExit('hijacked')")

    assert call(LOG).startswith("Log Summary\n")
