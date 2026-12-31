# ruff: noqa: N999  (plugin directory name follows the Hermes plugin convention)
"""Hermes Agent plugin: adaptive-executor terminal backend.

Registers a :class:`TerminalEnvironmentProvider` named ``adaptive_executor``
through the official plugin hook ``PluginContext.register_terminal_environment_provider``
(whitelisted in hermes_cli/plugin_isolation.py).  Hermes selects it with
``terminal.backend: adaptive_executor`` (or ``TERMINAL_ENV``); built-in
backends stay reserved and untouched.

The environment runs each command through the adaptive executor's
non-login bash backend — Hermes terminal commands are explicitly shell
scripts, so raw-script semantics are the caller's declared intent, never an
automatic reinterpretation of argv.  Every execution emits a correlation-ID
telemetry record (sizes/timings only, never raw output).
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

# The hermes launcher unsets PYTHONPATH; find optimizer_platform explicitly.
# Layouts handled: installed at ~/.hermes/plugins/<name>/ (no repo nearby →
# env var or canonical checkout) and in-repo at <repo>/plugins/<name>/.
_CANDIDATE_SRC = (
    os.environ.get("ADAPTIVE_EXECUTOR_SRC"),
    str(Path(__file__).resolve().parents[2] / "src"),
    "/mnt/e/env/harness/harness-optimization-platform/src",
)
for _src in _CANDIDATE_SRC:
    if _src and (Path(_src) / "optimizer_platform").is_dir() and _src not in sys.path:
        sys.path.append(_src)
        break

from optimizer_platform.integrations.executors.backends import (
    ExecutionBackend,
    execute,
)
from optimizer_platform.integrations.executors.telemetry import (
    TelemetryRecord,
    TelemetrySink,
)

_SINK = TelemetrySink()


class AdaptiveEnvironment:
    """TerminalEnvironment protocol implementation over the executor."""

    uses_host_filesystem = True

    def __init__(self, cwd: str, timeout: float) -> None:
        self._cwd = str(cwd)
        self._timeout = float(timeout)
        self._scratch = tempfile.mkdtemp(prefix="hermes-adaptive-")

    @property
    def cwd(self) -> str:
        return self._cwd

    def execute(
        self,
        command: str,
        cwd: str = "",
        *,
        timeout: int | None = None,
        stdin_data: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        resolved = str(cwd) if cwd else self._cwd
        correlation_id = uuid.uuid4().hex
        started = time.monotonic()
        outcome = execute(
            ExecutionBackend.BASH_NONLOGIN,
            command,
            cwd=resolved,
            timeout_seconds=float(timeout or self._timeout),
            input_text=stdin_data,
        )
        wall_ms = (time.monotonic() - started) * 1000
        returncode = outcome.returncode if outcome.returncode is not None else 124
        output = outcome.stdout
        if outcome.stderr:
            output = f"{output}\n{outcome.stderr}" if output else outcome.stderr
        _SINK.emit(
            TelemetryRecord(
                correlation_id=correlation_id,
                consumer="hermes",
                backend=ExecutionBackend.BASH_NONLOGIN.value,
                wall_ms=round(wall_ms, 3),
                success=not outcome.timed_out and returncode == 0,
                output_bytes=len(output.encode("utf-8", errors="replace")),
            )
        )
        result: dict[str, Any] = {"output": output, "returncode": returncode}
        if outcome.timed_out:
            result["timed_out"] = True
        return result

    def get_temp_dir(self) -> str:
        return self._scratch

    def cleanup(self) -> None:
        shutil.rmtree(self._scratch, ignore_errors=True)


try:  # inside Hermes the registry isinstance-checks the official ABC
    from agent.terminal_env_provider import (  # type: ignore[import-not-found]
        TerminalEnvironmentProvider as _ProviderBase,
    )
except Exception:  # noqa: BLE001 - standalone (repo tests, proof outside hermes)
    _ProviderBase = object  # type: ignore[assignment,misc]


class AdaptiveTerminalProvider(_ProviderBase):
    name = "adaptive_executor"

    def is_available(self) -> bool:
        return True

    def create_environment(self, *, cwd: str, timeout: int, **kwargs: Any) -> AdaptiveEnvironment:
        return AdaptiveEnvironment(cwd, timeout)


def register(ctx: Any) -> None:
    ctx.register_terminal_environment_provider(AdaptiveTerminalProvider())