"""Local subprocess sandbox; no container runtime or shell is required."""

from __future__ import annotations

import os
import re
import signal
import subprocess
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Any, cast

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
    redact_config,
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


_SECRET_ASSIGNMENT = re.compile(r"(?i)(api[_-]?key|token|password|secret)(\s*=\s*)\S+")
_SECRET_FLAG = re.compile(r"(?i)(--(?:api[_-]?key|token|password|secret))(\s+)\S+")


def _safe_text(value: bytes | str | None, limit: int = 4000) -> str:
    text = (
        value.decode("utf-8", "replace") if isinstance(value, bytes) else (value or "")
    )
    text = _SECRET_ASSIGNMENT.sub(r"\1\2[REDACTED]", text)
    text = _SECRET_FLAG.sub(r"\1\2[REDACTED]", text)
    return text[:limit]


def _safe_config(value: Any) -> Any:
    """Return a persistent metadata copy without credential values."""

    return redact_config(value)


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
            raise ValueError(
                "local compute rate must be a non-negative integer or unknown"
            )
        self.workspace_root = Path(workspace_root)
        self._allowed_commands = {tuple(command) for command in allowed_commands}
        if any(
            not command
            or any(
                not isinstance(argument, str) or not argument for argument in command
            )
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
        self._validate_surfaces(config)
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
        if isinstance(diff, Mapping) and diff.get("auto_fix", False):
            raise UnsupportedCapability("automatic diff correction is not verified")

    def _validate_surfaces(self, config: Mapping[str, Any]) -> None:
        """Reject orchestration surfaces in the low-level sequential runner."""

        if "agents" in config:
            raise UnsupportedCapability(
                "agents require a verified multi-agent executor"
            )
        if config.get("execution_mode", "sequential") != "sequential":
            raise UnsupportedCapability("only sequential execution is verified")
        if config.get("agent_count", 1) != 1:
            raise UnsupportedCapability(
                "multiple agents require a verified multi-agent executor"
            )
        for surface in (
            "supervisor_worker",
            "planning",
            "memory_policy",
            "skill_policy",
        ):
            value = config.get(surface)
            if isinstance(value, Mapping) and value.get("enabled", False):
                raise UnsupportedCapability(
                    f"{surface} requires an unsupported executor capability"
                )

    def _cost(
        self, elapsed: float, retry_elapsed: float, attempts: int
    ) -> CostBreakdown:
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
    def _context_text(
        task: Mapping[str, Any], context_policy: Mapping[str, Any]
    ) -> tuple[str, bool, bool, int, int]:
        """Compose operator-supplied context without reading hidden files."""

        parts = [str(task.get("input", ""))]
        if context_policy.get("include_history", False):
            history = task.get("history", "")
            if isinstance(history, (list, tuple)):
                parts.extend(str(item) for item in history)
            elif history:
                parts.append(str(history))
        related = task.get("related_files", [])
        if isinstance(related, str):
            related = [related]
        if not isinstance(related, (list, tuple)):
            raise ValueError("task.related_files must be a list of strings")  # noqa: TRY004
        if any(not isinstance(item, str) for item in related):
            raise ValueError("task.related_files must be a list of strings")
        parts.extend(related)
        text = " ".join(part for part in parts if part)
        chars_before = len(text)
        compressed = bool(context_policy.get("compress", False))
        if compressed:
            text = " ".join(text.split())
        chars_after = len(text)
        max_chars = context_policy.get("max_chars")
        truncated = max_chars is not None and chars_after > max_chars
        if max_chars is not None:
            text = text[:max_chars]
        return text, truncated, compressed, chars_before, chars_after

    @staticmethod
    def _allowed_diff(
        workspace: Path,
        allowed_paths: list[str],
        initial_input: bytes | None = None,
    ) -> list[str]:
        violations: list[str] = []
        input_path = workspace / "input.txt"
        if initial_input is not None and (
            not input_path.exists() or input_path.read_bytes() != initial_input
        ):
            violations.append("input.txt")
        for path in sorted(workspace.rglob("*")):
            if not path.is_file() or path.name == "input.txt":
                continue
            relative = path.relative_to(workspace).as_posix()
            if not any(
                PurePosixPath(relative).match(pattern) for pattern in allowed_paths
            ):
                violations.append(relative)
        return sorted(set(violations))

    @staticmethod
    def _output(
        request: ExecutionRequest,
        task: Mapping[str, Any],
        command: tuple[str, ...],
        selected_tool: str,
        workspace: Path,
        completed: subprocess.CompletedProcess[bytes] | None,
        exc: subprocess.TimeoutExpired | None,
        attempts: int,
        context_truncated: bool,
        context_compressed: bool,
        context_chars_before: int,
        context_chars_after: int,
        diff_violations: list[str],
        diff_reverted: list[str],
    ) -> dict[str, Any]:
        # debt3: the sandbox result builder always receives a validated
        # request config and a completed process when no timeout occurred;
        # the casts are runtime no-ops (behavior unchanged).
        config = cast(Mapping[str, Any], request.config)
        completed_result = cast(subprocess.CompletedProcess[bytes], completed)
        metadata = {
            key: _safe_text(str(value))
            for key, value in task.items()
            if key
            in {"task_id", "revision", "split", "verifier_ref", "environment_digest"}
        }
        return {
            "schema_version": 1,
            "task": metadata,
            "workspace": str(workspace),
            "command": [_safe_text(argument) for argument in command],
            "selected_tool": _safe_text(selected_tool),
            "returncode": None if completed is None else completed.returncode,
            "stdout": _safe_text(
                exc.stdout if exc is not None else completed_result.stdout
            ),
            "stderr": _safe_text(
                exc.stderr if exc is not None else completed_result.stderr
            ),
            "timed_out": exc is not None,
            "attempts": attempts,
            "context_truncated": context_truncated,
            "context_compressed": context_compressed,
            "context_chars_before": context_chars_before,
            "context_chars_after": context_chars_after,
            "diff_violations": diff_violations,
            "diff_reverted": diff_reverted,
            "verification_order": [
                _safe_text(str(item)) for item in config.get("verification_order", ())
            ],
            "applied_surfaces": sorted(config),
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
            billing_state="UNCERTAIN"
            if timed_out or costs.has_unknown()
            else "REPORTED",
            verifier_revision=request.verifier_revision,
            config=_safe_config(request.config),
        )

    def _select_command(
        self, task: Mapping[str, Any], config: Mapping[str, Any]
    ) -> tuple[tuple[str, ...], str]:
        raw_command = task.get("command", ())
        if isinstance(raw_command, (str, bytes)) or not raw_command:
            raise UnsupportedCapability(
                "task command must be a non-empty argument vector"
            )
        command = tuple(raw_command)
        if any(not isinstance(argument, str) or not argument for argument in command):
            raise UnsupportedCapability("task command must contain non-empty strings")

        selected_tool = command[0]
        candidates = task.get("tool_candidates")
        if candidates is not None:
            if not isinstance(candidates, Mapping):
                raise UnsupportedCapability("task.tool_candidates must be a mapping")
            candidate_commands: dict[str, tuple[str, ...]] = {}
            for name, candidate in candidates.items():
                if not isinstance(name, str) or not name:
                    raise UnsupportedCapability(
                        "tool candidate names must be non-empty strings"
                    )
                if isinstance(candidate, (str, bytes)) or not candidate:
                    raise UnsupportedCapability(
                        "tool candidate command must be an argv array"
                    )
                candidate_command = tuple(candidate)
                if any(
                    not isinstance(argument, str) or not argument
                    for argument in candidate_command
                ):
                    raise UnsupportedCapability(
                        "tool candidate command must contain non-empty strings"
                    )
                candidate_commands[name] = candidate_command

            tool_policy = config.get("tool_policy", {})
            if not isinstance(tool_policy, Mapping):
                tool_policy = {}
            allowed_tools = tool_policy.get("allowed_tools")
            top_level_allowlist = config.get("tool_allowlist")
            priority = tool_policy.get("priority")
            if priority is None:
                requested = task.get("selected_tool")
                if requested is None:
                    matches = [
                        name
                        for name, value in candidate_commands.items()
                        if value == command
                    ]
                    requested = matches[0] if matches else None
                priority = (
                    [requested] if requested is not None else sorted(candidate_commands)
                )
            for name in priority:
                selected_command = candidate_commands.get(name)
                if selected_command is None:
                    continue
                if allowed_tools is not None and name not in allowed_tools:
                    continue
                if top_level_allowlist is not None and name not in top_level_allowlist:
                    continue
                if selected_command not in self._allowed_commands:
                    continue
                command = selected_command
                selected_tool = name
                break
            else:
                raise UnsupportedCapability(
                    "no allowed tool candidate is operator-approved"
                )

        if command not in self._allowed_commands:
            raise UnsupportedCapability("task command is not in the operator allowlist")
        tool_allowlist = config.get("tool_allowlist")
        if tool_allowlist is not None and selected_tool not in tool_allowlist:
            raise UnsupportedCapability("task tool is outside the tool allowlist")
        tool_policy = config.get("tool_policy")
        if isinstance(tool_policy, Mapping):
            allowed_tools = tool_policy.get("allowed_tools")
            if allowed_tools is not None and selected_tool not in allowed_tools:
                raise UnsupportedCapability("task tool is outside the tool allowlist")
        return command, selected_tool

    def run(self, request: ExecutionRequest) -> ExecutionResult:
        if not isinstance(request.task, Mapping) or not isinstance(
            request.config, Mapping
        ):
            raise ValueError("local sandbox requires request.task and request.config")  # noqa: TRY004
        self._validate_config(request.config)
        task = dict(request.task)
        command, selected_tool = self._select_command(task, request.config)

        stop_policy = request.config.get("stop_policy", {})
        timeout = min(
            self._timeout, float(stop_policy.get("timeout_seconds", self._timeout))
        )
        context_policy = request.config.get("context_policy", {})
        if not isinstance(context_policy, Mapping):
            raise ValueError("context_policy must be a mapping")  # noqa: TRY004
        input_text, truncated, compressed, chars_before, chars_after = (
            self._context_text(task, context_policy)
        )

        retry_policy = request.config.get("retry_policy", {})
        max_attempts = retry_policy.get("max_attempts", 1)
        retry_on_nonzero = retry_policy.get("retry_on_nonzero_exit", False)
        if not isinstance(retry_on_nonzero, bool):
            raise ValueError("retry_on_nonzero_exit must be boolean")  # noqa: TRY004
        backoff = float(retry_policy.get("backoff_seconds", 0.0))

        # No workspace is created until every safety check above has passed.
        self.workspace_root.mkdir(parents=True, exist_ok=True)
        workspace = Path(
            tempfile.mkdtemp(
                prefix=f"{task.get('task_id', 'task')}-", dir=self.workspace_root
            )
        )
        (workspace / "input.txt").write_text(input_text, encoding="utf-8")
        if request.config.get("model_ref") is not None:
            (workspace / "model_ref.txt").write_text(
                str(request.config["model_ref"]), encoding="utf-8"
            )
        initial_input = (workspace / "input.txt").read_bytes()

        attempts = 0
        retry_elapsed = 0.0
        started = time.monotonic()
        while True:
            attempts += 1
            attempt_started = time.monotonic()
            try:
                process = subprocess.Popen(
                    command,
                    cwd=workspace,
                    env={
                        "PATH": os.environ.get("PATH", ""),
                        "PYTHONHASHSEED": "0",
                        "LANG": "C.UTF-8",
                    },
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    shell=False,
                    start_new_session=True,
                )
            except OSError as exc:
                # Do not include the command or OS error text in an exception:
                # either can contain an operator-supplied credential.
                raise ExecutionNotStarted(
                    f"could not start allowlisted command: {type(exc).__name__}"
                ) from exc
            try:
                stdout, stderr = process.communicate(timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                except OSError:
                    process.kill()
                process.communicate()
                # The command may have spawned children in its process group.
                # Wait briefly for those children to be reaped as well, so a
                # timeout does not return while a killed descendant is a zombie.
                deadline = time.monotonic() + 1.0
                while True:
                    try:
                        os.killpg(process.pid, 0)
                    except ProcessLookupError:
                        break
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(0.005)
                elapsed = time.monotonic() - started
                output = self._output(
                    request,
                    task,
                    command,
                    selected_tool,
                    workspace,
                    None,
                    exc,
                    attempts,
                    truncated,
                    compressed,
                    chars_before,
                    chars_after,
                    [],
                    [],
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
            completed = subprocess.CompletedProcess(
                command, process.returncode, stdout, stderr
            )
            if (
                completed.returncode != 0
                and retry_on_nonzero
                and attempts < max_attempts
            ):
                retry_elapsed += time.monotonic() - attempt_started
                if backoff:
                    time.sleep(backoff)
                continue
            break

        elapsed = time.monotonic() - started
        diff_policy = request.config.get("diff_policy")
        diff_violations: list[str] = []
        diff_reverted: list[str] = []
        if isinstance(diff_policy, Mapping) and "allowed_paths" in diff_policy:
            diff_violations = self._allowed_diff(
                workspace, list(diff_policy["allowed_paths"]), initial_input
            )
            if diff_violations and diff_policy.get("revert_on_failure", False):
                for relative in diff_violations:
                    path = workspace / relative
                    if relative == "input.txt":
                        path.write_bytes(initial_input)
                    elif path.is_file() or path.is_symlink():
                        path.unlink()
                    diff_reverted.append(relative)
        output = self._output(
            request,
            task,
            command,
            selected_tool,
            workspace,
            completed,
            None,
            attempts,
            truncated,
            compressed,
            chars_before,
            chars_after,
            diff_violations,
            diff_reverted,
        )
        status = (
            "SUCCEEDED"
            if completed.returncode == 0 and not diff_violations
            else "FAILED"
        )
        return self._result(
            request,
            status=status,
            output=output,
            elapsed=elapsed,
            retry_elapsed=retry_elapsed,
            attempts=attempts,
        )
