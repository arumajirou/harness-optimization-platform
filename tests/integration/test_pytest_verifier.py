import importlib


def _request(module, tmp_path, *paths):
    return module.VerificationRequest(
        test_paths=tuple(paths),
        cwd=str(tmp_path),
        timeout_seconds=10,
    )


def test_pytest_verifier_runs_tests_through_the_sandbox_port(tmp_path):
    contracts = importlib.import_module("optimizer_platform.contracts.verification")
    local_module = importlib.import_module(
        "optimizer_platform.integrations.sandboxes.local"
    )
    verifier_module = importlib.import_module(
        "optimizer_platform.integrations.evaluators.pytest_verifier"
    )
    (tmp_path / "test_sample.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )
    verifier = verifier_module.PytestVerifier(
        sandbox=local_module.LocalSandbox()
    )

    result = verifier.verify(_request(contracts, tmp_path, "test_sample.py"))

    assert result.succeeded
    assert result.returncode == 0
    assert not result.timed_out
    assert "1 passed" in result.stdout


def test_pytest_verifier_preserves_a_failing_test_result(tmp_path):
    contracts = importlib.import_module("optimizer_platform.contracts.verification")
    local_module = importlib.import_module(
        "optimizer_platform.integrations.sandboxes.local"
    )
    verifier_module = importlib.import_module(
        "optimizer_platform.integrations.evaluators.pytest_verifier"
    )
    (tmp_path / "test_sample.py").write_text(
        "def test_fail():\n    assert False\n", encoding="utf-8"
    )
    verifier = verifier_module.PytestVerifier(
        sandbox=local_module.LocalSandbox()
    )

    result = verifier.verify(_request(contracts, tmp_path, "test_sample.py"))

    assert not result.succeeded
    assert result.returncode != 0
    assert not result.timed_out


def test_pytest_verifier_satisfies_the_boundary_port(tmp_path):
    contracts = importlib.import_module("optimizer_platform.contracts.verification")
    local_module = importlib.import_module(
        "optimizer_platform.integrations.sandboxes.local"
    )
    verifier_module = importlib.import_module(
        "optimizer_platform.integrations.evaluators.pytest_verifier"
    )
    ports = importlib.import_module("optimizer_platform.contracts.ports")
    verifier = verifier_module.PytestVerifier(
        sandbox=local_module.LocalSandbox()
    )

    assert isinstance(ports.Verifier, type)
    assert isinstance(verifier, ports.Verifier)
    assert verifier.capabilities().supported == frozenset()
    assert _request(contracts, tmp_path, "test_sample.py").test_paths == (
        "test_sample.py",
    )
