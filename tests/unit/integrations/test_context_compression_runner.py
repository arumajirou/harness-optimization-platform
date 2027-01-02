import json
import sys
from pathlib import Path

import pytest

from optimizer_platform.integrations.context_compression.runner import (
    IsolatedCommandRunner,
)


def _runner(tmp_path: Path) -> IsolatedCommandRunner:
    return IsolatedCommandRunner(tmp_path / "isolated")


def test_runner_uses_argument_list_and_preserves_raw_output(tmp_path):
    runner = _runner(tmp_path)
    marker = tmp_path / "must-not-exist"
    result = runner.run(
        [sys.executable, "-c", "import sys; print(sys.argv[1])", f"a; touch {marker}"],
        input_bytes=b"ignored",
    )

    assert result.returncode == 0
    assert result.stdout.strip() == f"a; touch {marker}".encode()
    assert not marker.exists()
    assert result.stdout_path.read_bytes() == result.stdout
    assert result.stderr_path.read_bytes() == result.stderr


def test_runner_returns_nonzero_exit_without_raising(tmp_path):
    result = _runner(tmp_path).run([sys.executable, "-c", "raise SystemExit(7)"])

    assert result.returncode == 7
    assert result.timed_out is False


def test_runner_kills_timeout_and_marks_it(tmp_path):
    result = _runner(tmp_path).run(
        [sys.executable, "-c", "import time; time.sleep(5)"],
        timeout=0.05,
    )

    assert result.timed_out is True
    assert result.returncode != 0
    assert result.duration_seconds < 2


def test_runner_caps_both_streams_and_saves_bounded_raw_files(tmp_path):
    result = _runner(tmp_path).run(
        [
            sys.executable,
            "-c",
            "import sys; sys.stdout.write('o'*1000); sys.stderr.write('e'*1000)",
        ],
        max_output_bytes=16,
    )

    assert result.output_capped is True
    assert len(result.stdout) == 16
    assert len(result.stderr) == 16
    assert result.stdout_path.stat().st_size == 16
    assert result.stderr_path.stat().st_size == 16
    assert result.to_payload()["output_capped"] is True


def test_runner_creates_isolated_home_and_does_not_inherit_secrets(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("AUDIT_TEST_SECRET", "do-not-copy")
    runner = _runner(tmp_path)
    script = (
        "import json, os; "
        "print(json.dumps({'home': os.environ.get('HOME'), "
        "'xdg': os.environ.get('XDG_CONFIG_HOME'), "
        "'secret': os.environ.get('AUDIT_TEST_SECRET')}))"
    )

    result = runner.run([sys.executable, "-c", script], extra_env={"PYTHONPATH": ""})
    payload = json.loads(result.stdout)

    assert payload["secret"] is None
    assert Path(payload["home"]).is_relative_to(runner.work_dir)
    assert Path(payload["xdg"]).is_relative_to(runner.work_dir)
    assert payload["home"] != str(Path.home())


def test_runner_rejects_sensitive_environment_and_network_requests(tmp_path):
    runner = _runner(tmp_path)

    with pytest.raises(PermissionError):
        runner.run([sys.executable, "-c", "pass"], extra_env={"API_KEY": "secret"})
    with pytest.raises(PermissionError):
        runner.run(
            [sys.executable, "-c", "pass"], extra_env={"LD_PRELOAD": "untrusted.so"}
        )
    with pytest.raises(PermissionError):
        runner.run(
            [sys.executable, "-c", "pass"], extra_env={"SAFE_VALUE": "not-allowed"}
        )
    with pytest.raises(PermissionError):
        runner.run([sys.executable, "-c", "pass"], requires_network=True)
    with pytest.raises(PermissionError):
        runner.run([sys.executable, "-c", "pass"], requires_secrets=True)
