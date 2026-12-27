import importlib

import pytest


def test_fake_sandbox_returns_scripted_results_and_records_requests(tmp_path):
    contracts = importlib.import_module("optimizer_platform.contracts.sandbox")
    fake_module = importlib.import_module(
        "optimizer_platform.integrations.sandboxes.fake"
    )
    ports = importlib.import_module("optimizer_platform.contracts.ports")
    expected = contracts.SandboxResult(returncode=0, stdout="fake output")
    sandbox = fake_module.FakeSandbox(results=[expected])
    request = contracts.SandboxRequest(
        command=("fake-command",), cwd=str(tmp_path)
    )

    assert isinstance(sandbox, ports.Sandbox)
    assert sandbox.run(request) == expected
    assert sandbox.requests == (request,)
    with pytest.raises(RuntimeError, match="scripted"):
        sandbox.run(request)
