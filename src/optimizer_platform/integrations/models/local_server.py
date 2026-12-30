"""Bring a local model server back up before an execution is dispatched.

The server is an operator-supplied command.  This module neither downloads
models nor stops processes it did not start; health checks are loopback-only.
"""

from __future__ import annotations

import fcntl
import json
import os
import signal
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from optimizer_platform.contracts.capabilities import AdapterCapabilities
from optimizer_platform.contracts.execution import (
    ExecutionNotStarted,
    ExecutionRequest,
    ExecutionResult,
)
from optimizer_platform.contracts.ports import HarnessRunner

_POLL_SECONDS = 0.1
_PROBE_TIMEOUT = 2.0
_STOP_GRACE_SECONDS = 5.0
# Loopback traffic must not be routed through an HTTP proxy from the environment.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


@dataclass(frozen=True)
class ModelServerConfig:
    command: tuple[str, ...]
    health_url: str
    log_path: Path
    startup_timeout: float = 180.0
    max_start_attempts: int = 3
    backoff_seconds: float = 2.0

    def __post_init__(self) -> None:
        if (
            isinstance(self.command, (str, bytes))
            or not self.command
            or any(not isinstance(argument, str) for argument in self.command)
        ):
            raise ValueError("command must be a non-empty list of strings")
        url = urlsplit(self.health_url)
        if url.scheme != "http" or url.hostname not in {
            "127.0.0.1",
            "localhost",
            "::1",
        }:
            raise ValueError("health_url must be a loopback http URL")
        if self.startup_timeout <= 0 or self.backoff_seconds < 0:
            raise ValueError(
                "startup_timeout must be positive and backoff_seconds non-negative"
            )
        if (
            isinstance(self.max_start_attempts, bool)
            or not isinstance(self.max_start_attempts, int)
            or self.max_start_attempts < 1
        ):
            raise ValueError("max_start_attempts must be a positive integer")
        object.__setattr__(self, "command", tuple(self.command))
        object.__setattr__(self, "log_path", Path(self.log_path))

    @classmethod
    def load(cls, path: Path) -> ModelServerConfig:
        values: Any = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(values, dict):
            raise ValueError("model server config must be a JSON object")  # noqa: TRY004
        known = {field.name for field in fields(cls)}
        if set(values) - known or not {"command", "health_url", "log_path"} <= set(
            values
        ):
            raise ValueError("model server config has missing or unknown fields")
        return cls(**values)


@dataclass(frozen=True)
class ServerStatus:
    state: str  # already_running | started
    attempts: int = 0
    pid: int | None = None


class LocalModelServer:
    def __init__(self, config: ModelServerConfig) -> None:
        self.config = config

    def ensure_ready(self) -> ServerStatus:
        """Return once healthy, launching the server if nothing is listening.

        Raises ``ExecutionNotStarted`` after a bounded number of launches.
        """

        with self._launch_lock():
            state = self._probe()
            if state == "listening":
                # A server is loading or unhealthy.  Launching another would
                # compete for the same port and GPU memory, so only wait.
                deadline = time.monotonic() + self.config.startup_timeout
                while state == "listening" and time.monotonic() < deadline:
                    time.sleep(_POLL_SECONDS)
                    state = self._probe()
                if state == "listening":
                    raise ExecutionNotStarted(
                        "model server is listening but not healthy"
                    )
            if state == "ready":
                return ServerStatus("already_running")

            failure = ""
            for attempt in range(1, self.config.max_start_attempts + 1):
                if attempt > 1:
                    time.sleep(self.config.backoff_seconds * 2 ** (attempt - 2))
                started, pid, failure, retryable = self._launch()
                if started:
                    return ServerStatus("started", attempt, pid)
                if not retryable:
                    break
            raise ExecutionNotStarted(
                f"model server did not start after {attempt} attempt(s): {failure}"
            )

    def _probe(self) -> str:
        try:
            with _OPENER.open(self.config.health_url, timeout=_PROBE_TIMEOUT):
                return "ready"
        except urllib.error.HTTPError:
            return "listening"
        except urllib.error.URLError as exc:
            return (
                "down"
                if isinstance(exc.reason, ConnectionRefusedError)
                else "listening"
            )
        except OSError:
            return "listening"

    def _launch(self) -> tuple[bool, int | None, str, bool]:
        """Try one launch and return (started, pid, failure, retryable)."""

        with self.config.log_path.open("ab") as log:
            try:
                process = subprocess.Popen(
                    self.config.command,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    # The server must outlive this CLI and its terminal.
                    start_new_session=True,
                )
            except OSError as exc:
                return False, None, type(exc).__name__, True
        self._sidecar(".pid").write_text(f"{process.pid}\n", encoding="utf-8")
        try:
            deadline = time.monotonic() + self.config.startup_timeout
            while time.monotonic() < deadline:
                if self._probe() == "ready":
                    if process.poll() is None:
                        return True, process.pid, "", True
                    # A service manager owns the server; the launcher's PID is stale.
                    self._sidecar(".pid").unlink(missing_ok=True)
                    return True, None, "", True
                if process.poll():
                    self._stop(process)
                    return False, None, f"exit code {process.returncode}", True
                time.sleep(_POLL_SECONDS)
        except BaseException:
            self._stop(process)
            raise
        if process.poll() == 0:
            # The command handed off to a daemon that may still be loading;
            # launching again could duplicate it.
            return False, None, "startup timeout after launcher exited", False
        self._stop(process)
        return False, None, "startup timeout", True

    @staticmethod
    def _stop(process: subprocess.Popen[bytes]) -> None:
        """Stop only the process group created by this launch."""

        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(process.pid, sig)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=_STOP_GRACE_SECONDS)
                return
            except subprocess.TimeoutExpired:
                continue

    def _sidecar(self, suffix: str) -> Path:
        return self.config.log_path.with_name(self.config.log_path.name + suffix)

    @contextmanager
    def _launch_lock(self) -> Iterator[None]:
        self.config.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self._sidecar(".lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield


class ModelServerRunner:
    """Wrap a HarnessRunner so its local model server is up before dispatch."""

    def __init__(self, inner: HarnessRunner, server: LocalModelServer) -> None:
        self._inner = inner
        self._server = server

    def capabilities(self) -> AdapterCapabilities:
        return self._inner.capabilities()

    def prepare(self) -> None:
        self._server.ensure_ready()

    def run(self, request: ExecutionRequest) -> ExecutionResult:
        return self._inner.run(request)
