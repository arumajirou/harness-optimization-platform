"""Local model server supervision against real subprocesses on loopback."""

import os
import signal
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from optimizer_platform.contracts.execution import ExecutionNotStarted
from optimizer_platform.integrations.models.local_server import (
    LocalModelServer,
    ModelServerConfig,
)

FLAKY_SERVER = (
    Path(__file__).resolve().parents[2] / "examples/local_model_server/flaky_server.py"
)


@pytest.fixture
def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def cleanup():
    pids = []
    yield pids
    for pid in pids:
        os.killpg(pid, signal.SIGKILL)
        os.waitpid(pid, 0)


def _server(tmp_path, port, *, fail_times=0, command=None, **overrides):
    values = {
        "command": command
        or (
            sys.executable,
            str(FLAKY_SERVER),
            "--port",
            str(port),
            "--state",
            str(tmp_path / "launches"),
            "--fail-times",
            str(fail_times),
        ),
        "health_url": f"http://127.0.0.1:{port}/health",
        "log_path": tmp_path / "server.log",
        "startup_timeout": 10.0,
        "max_start_attempts": 3,
        "backoff_seconds": 0.01,
    }
    return LocalModelServer(ModelServerConfig(**{**values, **overrides}))


def test_refused_server_is_relaunched_until_it_starts(tmp_path, port, cleanup):
    status = _server(tmp_path, port, fail_times=2).ensure_ready()
    cleanup.append(status.pid)
    assert status.state == "started"
    assert status.attempts == 3
    assert "simulated startup failure 2" in (tmp_path / "server.log").read_text()


def test_healthy_server_is_not_launched_again(tmp_path, port, cleanup):
    cleanup.append(_server(tmp_path, port).ensure_ready().pid)
    status = _server(tmp_path, port).ensure_ready()
    assert status.state == "already_running"
    assert status.pid is None
    assert (tmp_path / "launches").read_text() == "1"


def test_start_attempts_are_bounded(tmp_path, port):
    with pytest.raises(ExecutionNotStarted, match="exit code 3"):
        _server(tmp_path, port, fail_times=99).ensure_ready()
    assert (tmp_path / "launches").read_text() == "3"


def test_missing_executable_is_a_start_failure(tmp_path, port):
    with pytest.raises(ExecutionNotStarted, match="FileNotFoundError"):
        _server(tmp_path, port, command=(str(tmp_path / "missing"),)).ensure_ready()


def test_hanging_start_is_stopped_before_the_next_attempt(tmp_path, port):
    marker = tmp_path / "pids"
    script = f"import os,time; open({str(marker)!r},'a').write(f'{{os.getpid()}}\\n'); time.sleep(60)"
    with pytest.raises(ExecutionNotStarted, match="startup timeout"):
        _server(
            tmp_path,
            port,
            command=(sys.executable, "-c", script),
            startup_timeout=1.0,
            max_start_attempts=2,
        ).ensure_ready()
    pids = [int(line) for line in marker.read_text().splitlines()]
    assert len(pids) == 2
    for pid in pids:
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


def test_listening_but_loading_server_is_not_duplicated(tmp_path):
    class Loading(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(503)
            self.end_headers()

        def log_message(self, *args):
            return

    httpd = HTTPServer(("127.0.0.1", 0), Loading)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        with pytest.raises(ExecutionNotStarted, match="not healthy"):
            _server(tmp_path, httpd.server_port, startup_timeout=0.3).ensure_ready()
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert not (tmp_path / "launches").exists()


@pytest.mark.parametrize(
    "overrides",
    [
        {"health_url": "http://example.com/health"},
        {"health_url": "https://127.0.0.1/health"},
        {"command": "server --port 1"},
        {"command": ()},
        {"max_start_attempts": 0},
        {"startup_timeout": 0},
    ],
)
def test_invalid_config_is_rejected(tmp_path, overrides):
    values = {
        "command": ("x",),
        "health_url": "http://127.0.0.1:1/health",
        "log_path": tmp_path / "l",
    }
    with pytest.raises(ValueError):
        ModelServerConfig(**{**values, **overrides})


def test_service_manager_launch_reports_no_pid(tmp_path, port, cleanup):
    """``systemctl start`` exits 0 while the service it started keeps running."""

    child = tmp_path / "service.pid"
    script = (
        "import subprocess, sys; p = subprocess.Popen(sys.argv[2:], start_new_session=True);"
        "open(sys.argv[1], 'w').write(str(p.pid))"
    )
    command = (
        sys.executable,
        "-c",
        script,
        str(child),
        sys.executable,
        "-c",
        "import time, runpy, sys; time.sleep(1); sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name='__main__')",
        str(FLAKY_SERVER),
        "--port",
        str(port),
        "--state",
        str(tmp_path / "launches"),
    )
    status = _server(tmp_path, port, command=command).ensure_ready()
    try:
        assert status.state == "started"
        assert status.pid is None
        assert not (tmp_path / "server.log.pid").exists()
        assert (tmp_path / "launches").read_text() == "1"
    finally:
        os.killpg(int(child.read_text()), signal.SIGKILL)
