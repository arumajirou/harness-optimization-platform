"""Serializable requests and results for isolated command execution."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SandboxRequest:
    command: tuple[str, ...]
    cwd: str
    timeout_seconds: float = 60.0

    def __post_init__(self) -> None:
        if isinstance(self.command, (str, bytes)) or not self.command:
            raise ValueError("command must be a non-empty sequence of strings")
        command = tuple(self.command)
        if any(not isinstance(argument, str) or not argument for argument in command):
            raise ValueError("command must contain non-empty strings")
        if not isinstance(self.cwd, str) or not self.cwd:
            raise ValueError("cwd must be a non-empty string")
        if isinstance(self.timeout_seconds, bool) or not isinstance(
            self.timeout_seconds, (int, float)
        ) or self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        object.__setattr__(self, "command", command)


@dataclass(frozen=True)
class SandboxResult:
    returncode: int | None
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False

    @property
    def succeeded(self) -> bool:
        return not self.timed_out and self.returncode == 0
