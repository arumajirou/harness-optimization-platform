"""Isolated subprocess execution for context-compression audits.

The runner is deliberately not a general-purpose shell wrapper.  It accepts an
argument vector, creates candidate-owned HOME/XDG directories, does not inherit
the caller's environment, and has no network/secret opt-in in this change.
"""

from __future__ import annotations

import hashlib
import os
import re
import signal
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

_SENSITIVE_ENV = re.compile(r"(?:KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL)", re.IGNORECASE)
_RESERVED_ENV = {
    "HOME",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_CACHE_HOME",
    "XDG_STATE_HOME",
    "TMPDIR",
}
_ALLOWED_EXTRA_ENV = {"PATH", "LANG", "LC_ALL", "PYTHONPATH", "NODE_PATH"}


@dataclass(frozen=True)
class CommandResult:
    """Bounded command output plus references to local raw-output files."""

    returncode: int | None
    stdout: bytes
    stderr: bytes
    stdout_path: Path
    stderr_path: Path
    duration_seconds: float
    timed_out: bool = False
    output_capped: bool = False

    def to_payload(self) -> dict[str, object]:
        """Return metadata only; never serialize command output or environment."""

        return {
            "returncode": self.returncode,
            "duration_seconds": self.duration_seconds,
            "timed_out": self.timed_out,
            "output_capped": self.output_capped,
            "stdout_bytes": len(self.stdout),
            "stderr_bytes": len(self.stderr),
            "stdout_sha256": hashlib.sha256(self.stdout).hexdigest(),
            "stderr_sha256": hashlib.sha256(self.stderr).hexdigest(),
            "stdout_path": str(self.stdout_path),
            "stderr_path": str(self.stderr_path),
        }


class IsolatedCommandRunner:
    """Run one command with candidate-owned directories and bounded output.

    ``work_dir`` must be a disposable directory owned by the caller.  The
    runner does not delete it, so the returned raw-output paths remain usable
    for a subsequent explicit retrieval test.  Callers should place it under
    an ignored run directory or a temporary directory.
    """

    def __init__(self, work_dir: Path) -> None:
        self.work_dir = Path(work_dir).resolve()
        self.work_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.home = self.work_dir / "home"
        self.xdg_config = self.work_dir / "xdg" / "config"
        self.xdg_data = self.work_dir / "xdg" / "data"
        self.xdg_cache = self.work_dir / "xdg" / "cache"
        self.xdg_state = self.work_dir / "xdg" / "state"
        self.tmp = self.work_dir / "tmp"
        self.raw_dir = self.work_dir / "raw"
        for directory in (
            self.home,
            self.xdg_config,
            self.xdg_data,
            self.xdg_cache,
            self.xdg_state,
            self.tmp,
            self.raw_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._run_count = 0

    def _environment(self, extra_env: Mapping[str, str] | None) -> dict[str, str]:
        # Only a small set of non-sensitive values is inherited.  In particular,
        # do not copy API keys, tokens, credentials, or the caller's HOME.
        environment = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "LANG": os.environ.get("LANG", "C.UTF-8"),
            "LC_ALL": os.environ.get("LC_ALL", "C.UTF-8"),
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.xdg_config),
            "XDG_DATA_HOME": str(self.xdg_data),
            "XDG_CACHE_HOME": str(self.xdg_cache),
            "XDG_STATE_HOME": str(self.xdg_state),
            "TMPDIR": str(self.tmp),
        }
        for key, value in (extra_env or {}).items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise TypeError("extra_env keys and values must be strings")
            if (
                key not in _ALLOWED_EXTRA_ENV
                or _SENSITIVE_ENV.search(key)
                or key in _RESERVED_ENV
            ):
                raise PermissionError(f"environment override is disabled: {key}")
            environment[key] = value
        return environment

    @staticmethod
    def _kill_process(process: subprocess.Popen[bytes]) -> None:
        # start_new_session makes the child a process-group leader on POSIX.
        # Kill the group so a candidate cannot leave a sleeping grandchild behind.
        if os.name == "posix":
            try:
                os.killpg(process.pid, signal.SIGKILL)
                return
            except (ProcessLookupError, PermissionError):
                pass
        process.kill()

    def run(
        self,
        command: Sequence[str],
        *,
        input_bytes: bytes = b"",
        timeout: float = 5.0,
        max_output_bytes: int = 65_536,
        cwd: Path | None = None,
        extra_env: Mapping[str, str] | None = None,
        requires_network: bool = False,
        requires_secrets: bool = False,
    ) -> CommandResult:
        """Execute ``command`` without a shell and return bounded output.

        Network and secret requirements are explicit rejection conditions, not
        hidden permissions.  Nonzero exit statuses are returned to the caller;
        timeout is represented by ``timed_out=True``.
        """

        if requires_network or requires_secrets:
            raise PermissionError(
                "network/secret command execution is disabled in this audit"
            )
        if isinstance(command, (str, bytes)) or not command:
            raise ValueError("command must be a non-empty argument sequence")
        arguments = tuple(command)
        if any(not isinstance(argument, str) for argument in arguments):
            raise TypeError("command arguments must be strings")
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        if isinstance(max_output_bytes, bool) or max_output_bytes <= 0:
            raise ValueError("max_output_bytes must be a positive integer")

        environment = self._environment(extra_env)
        self._run_count += 1
        stdout_path = self.raw_dir / f"stdout-{self._run_count}.bin"
        stderr_path = self.raw_dir / f"stderr-{self._run_count}.bin"
        started = time.monotonic()
        process = subprocess.Popen(
            arguments,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(cwd) if cwd is not None else str(self.work_dir),
            env=environment,
            shell=False,
            start_new_session=True,
        )
        timed_out = False
        try:
            stdout, stderr = process.communicate(
                input=bytes(input_bytes), timeout=timeout
            )
        except subprocess.TimeoutExpired:
            timed_out = True
            self._kill_process(process)
            stdout, stderr = process.communicate()
        stdout = stdout or b""
        stderr = stderr or b""
        duration = time.monotonic() - started

        output_capped = len(stdout) > max_output_bytes or len(stderr) > max_output_bytes
        bounded_stdout = stdout[:max_output_bytes]
        bounded_stderr = stderr[:max_output_bytes]
        stdout_path.write_bytes(bounded_stdout)
        stderr_path.write_bytes(bounded_stderr)
        return CommandResult(
            returncode=process.returncode,
            stdout=bounded_stdout,
            stderr=stderr_path.read_bytes(),
            stdout_path=stdout_path,
            stderr_path=stderr_path,
            duration_seconds=duration,
            timed_out=timed_out,
            output_capped=output_capped,
        )
