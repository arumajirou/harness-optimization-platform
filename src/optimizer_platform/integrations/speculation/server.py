"""Start one engine at a time on loopback, talk to it, and stop only it."""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .config import Variant
from .workload import Reply

# Loopback traffic must not be routed through an HTTP proxy from the environment.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_STOP_GRACE_SECONDS = 20.0


class ServerError(RuntimeError):
    """The engine could not be started or did not answer."""


def gpu_used_mib(index: int) -> int | None:
    """Memory in use on the card, or None when nvidia-smi cannot tell."""

    if shutil.which("nvidia-smi") is None:
        return None
    query = ["nvidia-smi", f"--id={index}", "--query-gpu=memory.used", "--format=csv,noheader,nounits"]
    try:
        done = subprocess.run(query, capture_output=True, text=True, timeout=30, check=True)
        return int(done.stdout.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(2)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def request(port: int, path: str, body: dict[str, Any] | None = None, timeout: float = 900) -> dict[str, Any]:
    data = None if body is None else json.dumps(body).encode()
    call = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, headers={"Content-Type": "application/json"}
    )
    try:
        with _OPENER.open(call, timeout=timeout) as answer:
            value = json.loads(answer.read())
    except (OSError, ValueError) as exc:  # URLError and HTTPError are OSErrors
        detail = f"HTTP {exc.code}" if isinstance(exc, urllib.error.HTTPError) else type(exc).__name__
        raise ServerError(f"{path}: {detail}") from exc
    if not isinstance(value, dict):
        raise ServerError(f"{path}: not a JSON object")
    return value


def chat(port: int, body: dict[str, Any], timeout: float = 900) -> tuple[Reply, dict[str, Any], dict[str, Any]]:
    """Return the reply, its token usage and the engine's own timings."""

    answer = request(port, "/v1/chat/completions", body, timeout)
    try:
        choice = answer["choices"][0]
        message = choice["message"]
        calls = tuple(
            (call["function"]["name"], call["function"]["arguments"]) for call in message.get("tool_calls") or ()
        )
        reply = Reply(message.get("content") or "", choice.get("finish_reason") or "", calls)
    except (KeyError, IndexError, TypeError) as exc:
        raise ServerError("chat: unexpected answer") from exc
    return reply, answer.get("usage") or {}, answer.get("timings") or {}


@contextmanager
def running(variant: Variant, port: int, log: Path, startup_timeout: float) -> Iterator[None]:
    """Run the variant's server; on every way out stop the process group we created."""

    if port_in_use(port):
        raise ServerError(f"port {port} is already in use")
    with log.open("ab") as output:
        try:
            process = subprocess.Popen(
                variant.command,
                cwd=variant.home or None,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError as exc:
            raise ServerError(f"cannot start: {type(exc).__name__}") from exc
    try:
        deadline = time.monotonic() + startup_timeout
        while True:
            if process.poll() is not None:
                raise ServerError(f"server ended with exit code {process.returncode}")
            try:
                health = request(port, "/health", timeout=5)
                if health.get("status") == "ok" and health.get("loaded", True):
                    break
            except ServerError:
                pass
            if time.monotonic() > deadline:
                raise ServerError("server was not ready in time")
            time.sleep(0.2)
        yield
    finally:
        _stop(process)


def _stop(process: subprocess.Popen[bytes]) -> None:
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=_STOP_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            continue
        if sig == signal.SIGTERM:
            # The leader has ended; give children a moment before the final signal.
            time.sleep(0.2)


def wait_for_gpu(index: int, limit_mib: int, seconds: float = 60) -> bool:
    """True once the card is free enough. An unreadable card is not free."""

    deadline = time.monotonic() + seconds
    while True:
        used = gpu_used_mib(index)
        if used is not None and used <= limit_mib:
            return True
        if used is None or time.monotonic() > deadline:
            return False
        time.sleep(1)
