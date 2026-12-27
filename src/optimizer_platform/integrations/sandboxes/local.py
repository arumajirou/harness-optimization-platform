"""Local subprocess sandbox; no container runtime or shell is required."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import Any, Mapping

from optimizer_platform.contracts.capabilities import (
    CAP_COST_REPORTING,
    AdapterCapabilities,
    UnsupportedCapability,
)
from optimizer_platform.contracts.execution import (
    NOT_APPLICABLE,
    CostBreakdown,
    ExecutionNotStarted,
    ExecutionRequest,
    ExecutionResult,
)
from optimizer_platform.contracts.harness import validate_harness_config
from optimizer_platform.contracts.sandbox import SandboxRequest, SandboxResult


def _text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


class LocalSandbox:
    """Execute an argument vector directly, with a bounded timeout."""

    def capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities()

    def run(self, request: SandboxRequest) -> SandboxResult:
        try:
            completed = subprocess.run(
                request.command,
                cwd=request.cwd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=request.timeout_seconds,
                check=False,
                shell=False,
            )
        except subprocess.TimeoutExpired as exc:
            return SandboxResult(
                returncode=None,
                stdout=_text(exc.stdout),
                stderr=_text(exc.stderr),
                timed_out=True,
            )
        return SandboxResult(
            returncode=completed.returncode,
            stdout=completed.stdout,
            stderr=completed.stderr,
        )


_SECRET_ASSIGNMENT = re.compile(
    r"(?i)(api[_-]?key|token|password|secret)(\s*=\s*)\S+"
)
_SECRET_FLAG = re.compile(
    r"(?i)(--(?:api[_-]?key|token|password|secret))(\s+)\S+"
)
_SENSITIVE_KEY = re.compile(r"(?i)(api[_-]?key|token|password|secret|credential)")


def _safe_text(value: bytes | str | None, limit: int = 4000) -> str:
    text = value.decode("utf-8", "replace") if isinstance(value, bytes) else (value or "")
    text = _SECRET_ASSIGNMENT.sub(r"\1\2[REDACTED]", text)
    text = _SECRET_FLAG.sub(r"\1\2[REDACTED]", text)
    return text[:limit]


def _safe_config(value: Any) -> Any:
    """Return a persistent metadata copy without credential values."""

    if isinstance(value, Mapping):
        return {
            key: "[REDACTED]"
            if isinstance(key, str) and _SENSITIVE_KEY.search(key)
            else _safe_config(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_safe_config(item) for item in value]
    if isinstance(value, str):
        return _safe_text(value)
    return value


class LocalSandboxRunner:
    """Run an operator-approved argv array in a fresh local workspace.

    This is a local test/execution adapter, not a container sandbox. Unsupported
    harness surfaces are rejected before a workspace or subprocess is created.
    """

    def __init__(
        self,
        workspace_root: str | Path,
        *,
        allowed_commands: set[tuple[str, ...]] | set[list[str]],
        timeout_seconds: float = 30.0,
        local_compute_rate_micro_usd_per_second: int | None = None,
        allowed_workspace_profiles: frozenset[str] = frozenset({"local"}),
    ) -> None:
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or timeout_seconds <= 0
        ):
            raise ValueError("timeout_seconds must be positive")
        if local_compute_rate_micro_usd_per_second is not None and (
            isinstance(local_compute_rate_micro_usd_per_second, bool)
            or not isinstance(local_compute_rate_micro_usd_per_second, int)
            or local_compute_rate_micro_usd_per_second < 0
        ):
            raise ValueError("local compute rate must be a non-negative integer or unknown")
        self.workspace_root = Path(workspace_root)
        self._allowed_commands = {tuple(command) for command in allowed_commands}
        if any(
            not command
            or any(not isinstance(argument, str) or not argument for argument in command)
            for command in self._allowed_commands
        ):
            raise ValueError("allowed commands must contain non-empty strings")
        self._timeout = float(timeout_seconds)
        self._rate = local_compute_rate_micro_usd_per_second
        self._profiles = frozenset(allowed_workspace_profiles)

    def capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities(frozenset({CAP_COST_REPORTING}))

    def _validate_config(self, config: Mapping[str, Any]) -> None:
        validate_harness_config(config)
        profile = config.get("workspace_profile", "local")
        if profile not in self._profiles:
            raise UnsupportedCapability(f"workspace profile is not verified: {profile}")
        if config.get("execution_mode", "sequential") != "sequential":
            raise UnsupportedCapability("only sequential execution is verified")
        if config.get("agent_count", 1) != 1:
            raise UnsupportedCapability(
                "multiple agents require a verified multi-agent executor"
            )
        for surface in ("supervisor_worker", "planning", "memory_policy", "skill_policy"):
            value = config.get(surface)
            if isinstance(value, Mapping) and value.get("enabled", False):
                raise UnsupportedCapability(
                    f"{surface} requires an unsupported executor capability"
                )
        controls = config.get("security_controls", [])
        if not isinstance(controls, (list, tuple)):
            raise UnsupportedCapability("security_controls must be a list")
        allowed_controls = {
            "secret_redaction",
            "command_allowlist",
            "workspace_isolation",
        }
        if any(control not in allowed_controls for control in controls):
            raise UnsupportedCapability(
                "unsupported or weakening security control requested"
            )
        diff = config.get("diff_policy")
        if isinstance(diff, Mapping) and (
            diff.get("auto_fix", False) or diff.get("revert_on_failure", False)
        ):
            raise UnsupportedCapability("automatic diff correction/revert is not verified")

    def _cost(self, elapsed: float, retry_elapsed: float, attempts: int) -> CostBreakdown:
        if self._rate is None:
            return CostBreakdown()
        local_compute = max(0, int(max(0.0, elapsed - retry_elapsed) * self._rate))
        retries: int | str = NOT_APPLICABLE
        if attempts > 1:
            retries = max(0, int(retry_elapsed * self._rate))
        return CostBreakdown(
            target_agent=NOT_APPLICABLE,
            candidate_generation=NOT_APPLICABLE,
            reflection=NOT_APPLICABLE,
            judge=NOT_APPLICABLE,
            retries=retries,
            local_compute=local_compute,
        )

    @staticmethod
    def _allowed_diff(workspace: Path, allowed_paths: list[str]) -> list[str]:
        violations: list[str] = []
        for path in sorted(workspace.rglob("*")):
            if not path.is_file() or path.name == "input.txt":
                continue
            relative = path.relative_to(workspace).as_posix()
            if not any(PurePosixPath(relative).match(pattern) for pattern in allowed_paths):
                violations.append(relative)
        return violations

    @staticmethod
    def _output(
        request: ExecutionRequest,
        task: Mapping[str, Any],
        command: tuple[str, ...],
        workspace: Path,
        completed: subprocess.CompletedProcess[bytes] | None,
        exc: subprocess.TimeoutExpired | None,
        attempts: int,
        context_truncated: bool,
        diff_violations: list[str],
    ) -> dict[str, Any]:
        metadata = {
            key: _safe_text(str(value))
            for key, value in task.items()
            if key in {"task_id", "revision", "split", "verifier_ref", "environment_digest"}
        }
        return {
            "schema_version": 1,
            "task": metadata,
            "workspace": str(workspace),
            "command": [_safe_text(argument) for argument in command],
            "selected_tool": _safe_text(command[0]),
            "returncode": None if completed is None else completed.returncode,
            "stdout": _safe_text(exc.stdout if exc is not None else completed.stdout),
            "stderr": _safe_text(exc.stderr if exc is not None else completed.stderr),
            "timed_out": exc is not None,
            "attempts": attempts,
            "context_truncated": context_truncated,
            "diff_violations": diff_violations,
            "verification_order": [
                _safe_text(str(item))
                for item in request.config.get("verification_order", ())
            ],
            "applied_surfaces": sorted(request.config),
        }

    def _result(
        self,
        request: ExecutionRequest,
        *,
        status: str,
        output: dict[str, Any],
        elapsed: float,
        retry_elapsed: float,
        attempts: int,
        timed_out: bool = False,
    ) -> ExecutionResult:
        costs = self._cost(elapsed, retry_elapsed, attempts)
        return ExecutionResult(
            config_hash=request.config_hash,
            task_revision=request.task_revision,
            environment_revision=request.environment_revision,
            terminal_status=status,
            evidence_refs=(request.idempotency_key,) if request.idempotency_key else (),
            cost_breakdown=costs,
            output=output,
            idempotency_key=request.idempotency_key,
            reservation_id=request.reservation_id,
            billing_state="UNCERTAIN" if timed_out or costs.has_unknown() else "REPORTED",
            verifier_revision=request.verifier_revision,
            config=_safe_config(request.config),
        )

    def run(self, request: ExecutionRequest) -> ExecutionResult:
        if not isinstance(request.task, Mapping) or not isinstance(request.config, Mapping):
            raise ValueError("local sandbox requires request.task and request.config")
        self._validate_config(request.config)
        task = dict(request.task)
        raw_command = task.get("command", ())
        if isinstance(raw_command, (str, bytes)) or not raw_command:
            raise UnsupportedCapability("task command must be a non-empty argument vector")
        command = tuple(raw_command)
        if any(not isinstance(argument, str) or not argument for argument in command):
            raise UnsupportedCapability("task command must contain non-empty strings")
        if command not in self._allowed_commands:
            raise UnsupportedCapability("task command is not in the operator allowlist")

        tool_allowlist = request.config.get("tool_allowlist")
        if tool_allowlist is not None and command[0] not in tool_allowlist:
            raise UnsupportedCapability("task tool is outside the tool allowlist")
        tool_policy = request.config.get("tool_policy")
        if isinstance(tool_policy, Mapping):
            allowed_tools = tool_policy.get("allowed_tools")
            if allowed_tools is not None and command[0] not in allowed_tools:
                raise UnsupportedCapability("task tool is outside the tool allowlist")

        stop_policy = request.config.get("stop_policy", {})
        timeout = min(
            self._timeout, float(stop_policy.get("timeout_seconds", self._timeout))
        )
        context_policy = request.config.get("context_policy", {})
        max_chars = context_policy.get("max_chars")
        input_text = str(task.get("input", ""))
        truncated = max_chars is not None and len(input_text) > max_chars
        if max_chars is not None:
            input_text = input_text[:max_chars]

        retry_policy = request.config.get("retry_policy", {})
        max_attempts = retry_policy.get("max_attempts", 1)
        retry_on_nonzero = retry_policy.get("retry_on_nonzero_exit", False)
        if not isinstance(retry_on_nonzero, bool):
            raise ValueError("retry_on_nonzero_exit must be boolean")
        backoff = float(retry_policy.get("backoff_seconds", 0.0))

        # No workspace is created until every safety check above has passed.
        self.workspace_root.mkdir(parents=True, exist_ok=True)
        workspace = Path(
            tempfile.mkdtemp(
                prefix=f"{task.get('task_id', 'task')}-", dir=self.workspace_root
            )
        )
        (workspace / "input.txt").write_text(input_text, encoding="utf-8")

        attempts = 0
        retry_elapsed = 0.0
        started = time.monotonic()
        while True:
            attempts += 1
            attempt_started = time.monotonic()
            try:
                completed = subprocess.run(
                    command,
                    cwd=workspace,
                    env={
                        "PATH": os.environ.get("PATH", ""),
                        "PYTHONHASHSEED": "0",
                        "LANG": "C.UTF-8",
                    },
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=timeout,
                    check=False,
                    shell=False,
                )
            except subprocess.TimeoutExpired as exc:
                elapsed = time.monotonic() - started
                output = self._output(
                    request, task, command, workspace, None, exc, attempts,
                    truncated, [],
                )
                return self._result(
                    request,
                    status="TIMED_OUT",
                    output=output,
                    elapsed=elapsed,
                    retry_elapsed=retry_elapsed,
                    attempts=attempts,
                    timed_out=True,
                )
            except OSError as exc:
                # Do not include the command or OS error text in an exception:
                # either can contain an operator-supplied credential.
                raise ExecutionNotStarted(
                    f"could not start allowlisted command: {type(exc).__name__}"
                ) from exc
            if completed.returncode != 0 and retry_on_nonzero and attempts < max_attempts:
                retry_elapsed += time.monotonic() - attempt_started
                if backoff:
                    time.sleep(backoff)
                continue
            break

        elapsed = time.monotonic() - started
        diff_policy = request.config.get("diff_policy")
        diff_violations: list[str] = []
        if isinstance(diff_policy, Mapping) and "allowed_paths" in diff_policy:
            diff_violations = self._allowed_diff(
                workspace, list(diff_policy["allowed_paths"])
            )
        output = self._output(
            request, task, command, workspace, completed, None, attempts,
            truncated, diff_violations,
        )
        status = "SUCCEEDED" if completed.returncode == 0 and not diff_violations else "FAILED"
        return self._result(
            request,
            status=status,
            output=output,
            elapsed=elapsed,
            retry_elapsed=retry_elapsed,
            attempts=attempts,
        )
