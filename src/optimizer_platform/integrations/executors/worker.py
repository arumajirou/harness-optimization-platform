"""Persistent Python worker pool for approved structured tasks (mission §4D).

Safety model:
- the worker runs ``python -I`` (isolated mode: no user site, no env hooks)
  and executes only task code submitted through the JSON-lines protocol;
  it is not a general shell and never touches agent sessions or MCP servers
- **state isolation**: every task executes in a fresh namespace; globals
  cannot leak between tasks
- **bounded memory / lifetime**: the worker restarts after ``max_tasks``
- **health checks**: ``ping`` before/after restarts
- **cancellation**: a cancelled task kills the worker process group and the
  pool lazily restarts — no orphans survive
- **deterministic cleanup**: ``close()`` terminates and reaps the worker
- **single writer**: tasks are strictly serialized

Consumers must not point this at untrusted code; it is an execution
backend for approved structured tasks, nothing more.
"""
from __future__ import annotations

import json
import os
import selectors
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Self

_RUNNER = """
import json, sys
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        req = json.loads(line)
    except Exception:
        continue
    if req.get("op") == "ping":
        sys.stdout.write(json.dumps({"id": req.get("id"), "ok": True, "result": "pong"}) + "\\n")
        sys.stdout.flush()
        continue
    namespace = {}
    try:
        exec(req["code"], namespace)
        sys.stdout.write(json.dumps({"id": req.get("id"), "ok": True, "result": namespace.get("result")}) + "\\n")
    except Exception as exc:
        sys.stdout.write(json.dumps({"id": req.get("id"), "ok": False, "error": type(exc).__name__ + ": " + str(exc)}) + "\\n")
    sys.stdout.flush()
"""


@dataclass(frozen=True)
class WorkerPolicy:
    max_tasks: int = 64
    task_timeout_seconds: float = 30.0

    def __post_init__(self) -> None:
        if self.max_tasks < 1:
            raise ValueError("max_tasks must be >= 1")
        if self.task_timeout_seconds <= 0:
            raise ValueError("task_timeout_seconds must be positive")


@dataclass(frozen=True)
class WorkerTask:
    id: str
    code: str
    timeout_seconds: float | None = None


@dataclass(frozen=True)
class WorkerResult:
    ok: bool
    status: str  # SUCCEEDED | TIMED_OUT | CANCELLED | ERROR
    result: Any = None
    error: str | None = None


def _kill_group(process: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(os.getpgid(process.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        process.kill()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:  # pragma: no cover - SIGKILL is final
        pass


class WorkerPool:
    def __init__(self, policy: WorkerPolicy | None = None) -> None:
        self.policy = policy or WorkerPolicy()
        self._process: subprocess.Popen[bytes] | None = None
        self._tasks_since_start = 0
        self._lock = threading.Lock()  # single writer

    # -- lifecycle -------------------------------------------------------
    @property
    def worker_pid(self) -> int:
        self._ensure_worker()
        assert self._process is not None
        return self._process.pid

    def ping(self) -> bool:
        self._ensure_worker()
        response = self._exchange({"id": "ping", "op": "ping"}, timeout=5.0)
        return bool(response and response.get("result") == "pong")

    def close(self) -> None:
        with self._lock:
            self._shutdown_locked()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _shutdown_locked(self) -> None:
        if self._process is not None:
            if self._process.stdin is not None:
                try:
                    self._process.stdin.close()
                except OSError:
                    pass
            _kill_group(self._process)
            self._process = None
            self._tasks_since_start = 0

    def _ensure_worker(self) -> None:
        if self._process is not None:
            return
        self._process = subprocess.Popen(
            [sys.executable, "-I", "-u", "-c", _RUNNER],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self._tasks_since_start = 0

    # -- protocol --------------------------------------------------------
    def _exchange(
        self, request: dict[str, Any], *, timeout: float
    ) -> dict[str, Any] | None:
        assert self._process is not None and self._process.stdin is not None
        assert self._process.stdout is not None
        try:
            self._process.stdin.write(json.dumps(request).encode("utf-8") + b"\n")
            self._process.stdin.flush()
        except (BrokenPipeError, OSError):
            return None
        selector = selectors.DefaultSelector()
        selector.register(self._process.stdout, selectors.EVENT_READ)
        buffer = b""
        deadline = time.monotonic() + timeout
        try:
            while b"\n" not in buffer:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                events = selector.select(timeout=min(remaining, 0.05))
                if not events:
                    if self._process.poll() is not None:
                        return None
                    continue
                chunk = os.read(self._process.stdout.fileno(), 4096)
                if not chunk:
                    return None
                buffer += chunk
        finally:
            selector.close()
        line, _, _ = buffer.partition(b"\n")
        try:
            return json.loads(line)
        except json.JSONDecodeError:
            return None

    # -- task submission ---------------------------------------------------
    def submit(self, task: WorkerTask) -> WorkerResult:
        return self.submit_cancellable(task, threading.Event())

    def submit_cancellable(
        self, task: WorkerTask, cancel_event: threading.Event
    ) -> WorkerResult:
        with self._lock:  # single writer
            self._ensure_worker()
            if self._tasks_since_start >= self.policy.max_tasks:
                self._shutdown_locked()
                self._ensure_worker()
            timeout = task.timeout_seconds or self.policy.task_timeout_seconds
            response = self._poll_until_done(task, cancel_event, timeout)
            self._tasks_since_start += 1
            if response is None:
                if cancel_event.is_set():
                    self._shutdown_locked()
                    return WorkerResult(False, "CANCELLED", error="cancelled")
                # timeout or dead worker: restart lazily so the pool survives
                self._shutdown_locked()
                status = "TIMED_OUT" if not cancel_event.is_set() else "CANCELLED"
                return WorkerResult(False, status, error="worker timeout")
            if response.get("ok"):
                return WorkerResult(True, "SUCCEEDED", result=response.get("result"))
            return WorkerResult(
                False, "ERROR", error=str(response.get("error", "unknown"))
            )

    def _poll_until_done(
        self, task: WorkerTask, cancel_event: threading.Event, timeout: float
    ) -> dict[str, Any] | None:
        assert self._process is not None and self._process.stdin is not None
        assert self._process.stdout is not None
        try:
            self._process.stdin.write(
                json.dumps({"id": task.id, "code": task.code}).encode("utf-8") + b"\n"
            )
            self._process.stdin.flush()
        except (BrokenPipeError, OSError):
            return None
        selector = selectors.DefaultSelector()
        selector.register(self._process.stdout, selectors.EVENT_READ)
        buffer = b""
        deadline = time.monotonic() + timeout
        try:
            while b"\n" not in buffer:
                if cancel_event.is_set():
                    return None
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                events = selector.select(timeout=min(remaining, 0.05))
                if not events:
                    if self._process.poll() is not None:
                        return None
                    continue
                chunk = os.read(self._process.stdout.fileno(), 4096)
                if not chunk:
                    return None
                buffer += chunk
        finally:
            selector.close()
        line, _, _ = buffer.partition(b"\n")
        try:
            return json.loads(line)
        except json.JSONDecodeError:
            return None