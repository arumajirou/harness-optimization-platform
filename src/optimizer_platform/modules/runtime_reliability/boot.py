"""Phase D — bounded, isolated boot checks; BLOCKED never restarts services."""
from __future__ import annotations

import multiprocessing
import os
import signal
import time
from collections.abc import Callable
from dataclasses import dataclass
from multiprocessing.process import BaseProcess
from threading import Event

REQUIRED_BOOT_ORDER = (
    "boot_id", "gpu_driver_health", "gpu_lease_integrity",
    "basalt_health", "router_health", "model_identity",
    "endpoint_readiness", "client_configuration", "api_smoke_test",
)


@dataclass(frozen=True)
class StepResult:
    name: str
    ok: bool
    attempts: int
    failure: str | None = None


@dataclass(frozen=True)
class BootResult:
    status: str  # READY | BLOCKED
    blocked_at: str | None
    results: tuple[StepResult, ...]


def _run_check_worker(check: Callable[[], bool], attempts_limit: int, result_pipe: object) -> None:
    """Child entry point. Never return arbitrary callback values over IPC."""
    try:
        if os.name == "posix":
            os.setsid()
        attempts = 0
        ok = False
        while attempts < attempts_limit:
            attempts += 1
            try:
                ok = bool(check())
            except BaseException:  # noqa: BLE001 -- callback failure consumes a retry
                ok = False
            if ok:
                break
        result_pipe.send((ok, attempts))  # type: ignore[attr-defined]
    except BaseException:  # noqa: BLE001 -- parent classifies missing IPC as worker crash
        return
    finally:
        result_pipe.close()  # type: ignore[attr-defined]


class BootRecoveryCoordinator:
    def __init__(
        self,
        steps: list[tuple[str, Callable[[], bool]]],
        required_order: list[str] | None = None,
        max_retries: int = 2,
        timeout_s: float = 5.0,
        cleanup_timeout_s: float = 0.25,
        cancel_event: Event | None = None,
    ):
        names = [name for name, _ in steps]
        if (
            (required_order is not None and tuple(required_order) != REQUIRED_BOOT_ORDER)
            or tuple(names) != REQUIRED_BOOT_ORDER
        ):
            raise ValueError("boot checks must exactly match the required order")
        if max_retries < 0:
            raise ValueError("max_retries must be non-negative")
        if timeout_s <= 0 or cleanup_timeout_s <= 0:
            raise ValueError("worker timeouts must be positive")
        self.steps = tuple(steps)
        self.max_retries = max_retries
        self.timeout_s = timeout_s
        self.cleanup_timeout_s = cleanup_timeout_s
        self.cancel_event = cancel_event

    def run(self) -> BootResult:
        results: list[StepResult] = []
        for name, check in self.steps:
            ok, attempts, failure = self._run_bounded(check)
            results.append(StepResult(name, ok, attempts, failure))
            if not ok:
                return BootResult("BLOCKED", name, tuple(results))
        return BootResult("READY", None, tuple(results))

    def _run_bounded(self, check: Callable[[], bool]) -> tuple[bool, int, str | None]:
        """Run retries in a disposable process with a hard parent deadline.

        POSIX workers start a new session so timeout cleanup can kill the
        worker process group. Callbacks are checks and must communicate their
        result through their return value; child-local mutations are isolated.
        """
        if "spawn" not in multiprocessing.get_all_start_methods():
            return False, 0, "unsupported-platform: spawn worker isolation unavailable"
        if self.cancel_event is not None and self.cancel_event.is_set():
            return False, 0, "cancelled"
        # spawn avoids inheriting locks and partially initialized state from a
        # multithreaded parent. Checks therefore must be importable/pickleable.
        context = multiprocessing.get_context("spawn")
        parent, child = context.Pipe(duplex=False)
        process = context.Process(
            target=_run_check_worker,
            args=(check, self.max_retries + 1, child),
            daemon=True,
        )
        started = time.monotonic()
        try:
            process.start()
        except Exception as exc:  # noqa: BLE001 -- worker startup must fail closed
            parent.close()
            child.close()
            return False, 0, f"worker-start-failed: {type(exc).__name__}"
        child.close()
        deadline = started + self.timeout_s
        payload: tuple[bool, int] | None = None
        failure: str | None = None
        try:
            while True:
                if self.cancel_event is not None and self.cancel_event.is_set():
                    failure = "cancelled"
                    break
                if parent.poll(0.01):
                    try:
                        result = parent.recv()
                    except EOFError:
                        failure = f"worker-crashed: exitcode={process.exitcode}"
                    else:
                        if isinstance(result, tuple) and len(result) == 2:
                            payload = result
                        else:
                            failure = "worker-crashed: invalid result"
                    break
                if not process.is_alive():
                    failure = f"worker-crashed: exitcode={process.exitcode}"
                    break
                if time.monotonic() >= deadline:
                    failure = "timeout"
                    break
        finally:
            parent.close()
        if failure is not None:
            if not self._stop_worker(process):
                return False, 0, f"worker-cleanup-failed: {failure}"
            return False, 0, failure
        process.join(self.cleanup_timeout_s)
        if process.is_alive():
            cleaned = self._stop_worker(process)
            reason = "worker-cleanup-failed" if not cleaned else "worker-exited-after-result"
            return False, payload[1] if payload else 0, reason
        if payload is None:
            return False, 0, f"worker-crashed: exitcode={process.exitcode}"
        ok, attempts = payload
        return bool(ok), int(attempts), None if ok else "checks-failed"

    def _stop_worker(self, process: BaseProcess) -> bool:
        if not process.is_alive():
            process.join(self.cleanup_timeout_s)
            return not process.is_alive()
        worker_pid = process.pid
        if worker_pid is None:
            return not process.is_alive()
        try:
            if os.name == "posix":
                os.killpg(worker_pid, signal.SIGTERM)
            else:
                process.terminate()
        except ProcessLookupError:
            if process.is_alive():
                process.terminate()
        process.join(self.cleanup_timeout_s)
        if process.is_alive():
            try:
                if os.name == "posix":
                    os.killpg(worker_pid, signal.SIGKILL)
                else:
                    process.kill()
            except ProcessLookupError:
                if process.is_alive():
                    process.kill()
            process.join(self.cleanup_timeout_s)
        return not process.is_alive()
