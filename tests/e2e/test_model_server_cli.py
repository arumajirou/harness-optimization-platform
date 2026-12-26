"""CLI recovery from a local model server that is down."""

import json
import os
import signal
import socket
import sys
from pathlib import Path

from optimizer_platform.interfaces.cli.main import main

FLAKY_SERVER = Path(__file__).resolve().parents[2] / "examples/local_model_server/flaky_server.py"


def _run(capsys, *argv):
    code = main(list(argv))
    return code, json.loads(capsys.readouterr().out)


def _config(tmp_path, fail_times):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    path = tmp_path / "server.json"
    path.write_text(json.dumps({
        "command": [sys.executable, str(FLAKY_SERVER), "--port", str(port),
                    "--state", str(tmp_path / "launches"), "--fail-times", str(fail_times)],
        "health_url": f"http://127.0.0.1:{port}/health",
        "log_path": str(tmp_path / "server.log"),
        "startup_timeout": 10,
        "max_start_attempts": 2,
        "backoff_seconds": 0.01,
    }))
    return str(path)


def test_experiment_recovers_when_the_model_server_comes_back(tmp_path, capsys):
    db = ["--db", str(tmp_path / "cli.sqlite")]
    config = _config(tmp_path, fail_times=2)
    baseline = _run(capsys, *db, "experiment", "create", "--id", "e1")
    assert baseline[0] == 0
    run = [*db, "experiment", "run", "--id", "e1", "--model-server", config]

    code, payload = _run(capsys, *run)
    assert code == 1
    assert payload["reasons"] == ["execution_not_started"]
    assert payload["trial_count"] == 0

    code, payload = _run(capsys, *run)
    try:
        assert code == 0
        assert payload["gate"] == "PASS"
        code, status = _run(capsys, "model-server", "ensure", "--config", config)
        assert code == 0 and status["state"] == "already_running"
    finally:
        pid = json.loads((tmp_path / "server.log.pid").read_text())
        os.killpg(pid, signal.SIGKILL)
        os.waitpid(pid, 0)


def test_ensure_reports_failure_without_exposing_the_command(tmp_path, capsys):
    code, payload = _run(capsys, "model-server", "ensure", "--config", _config(tmp_path, fail_times=99))
    assert code == 1
    assert payload["state"] == "start_failed"
    assert "flaky_server" not in json.dumps(payload)
