import importlib
import sys

import pytest


def test_local_sandbox_runs_a_command_without_a_shell(tmp_path):
    sandbox_module = importlib.import_module(
        "optimizer_platform.contracts.sandbox"
    )
    local_module = importlib.import_module(
        "optimizer_platform.integrations.sandboxes.local"
    )
    sandbox = local_module.LocalSandbox()
    request = sandbox_module.SandboxRequest(
        command=(
            sys.executable,
            "-c",
            "import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)",
        ),
        cwd=str(tmp_path),
        timeout_seconds=5,
    )

    result = sandbox.run(request)

    assert result.returncode == 3
    assert result.stdout.strip() == "out"
    assert result.stderr.strip() == "err"
    assert not result.timed_out
    assert not result.succeeded


def test_local_sandbox_marks_timeout_without_reporting_success(tmp_path):
    sandbox_module = importlib.import_module(
        "optimizer_platform.contracts.sandbox"
    )
    local_module = importlib.import_module(
        "optimizer_platform.integrations.sandboxes.local"
    )
    result = local_module.LocalSandbox().run(
        sandbox_module.SandboxRequest(
            command=(sys.executable, "-c", "import time; time.sleep(2)"),
            cwd=str(tmp_path),
            timeout_seconds=0.05,
        )
    )

    assert result.timed_out
    assert result.returncode is None
    assert not result.succeeded


def test_local_sandbox_satisfies_the_boundary_port(tmp_path):
    sandbox_module = importlib.import_module(
        "optimizer_platform.contracts.sandbox"
    )
    local_module = importlib.import_module(
        "optimizer_platform.integrations.sandboxes.local"
    )
    ports = importlib.import_module("optimizer_platform.contracts.ports")
    sandbox = local_module.LocalSandbox()

    assert isinstance(ports.Sandbox, type)
    assert isinstance(sandbox, ports.Sandbox)


@pytest.mark.parametrize("command", ["echo unsafe", (), ("",)])
def test_sandbox_request_rejects_invalid_commands(command, tmp_path):
    sandbox_module = importlib.import_module(
        "optimizer_platform.contracts.sandbox"
    )

    with pytest.raises(ValueError):
        sandbox_module.SandboxRequest(command=command, cwd=str(tmp_path))
