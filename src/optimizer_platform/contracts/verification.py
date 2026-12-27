"""Boundary DTOs for verifier adapters."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class VerificationRequest:
    test_paths: tuple[str, ...]
    cwd: str
    timeout_seconds: float = 60.0

    def __post_init__(self) -> None:
        if isinstance(self.test_paths, (str, bytes)) or not self.test_paths:
            raise ValueError("test_paths must be a non-empty sequence")
        paths = tuple(self.test_paths)
        if any(not isinstance(path, str) or not path for path in paths):
            raise ValueError("test_paths must contain non-empty strings")
        if not isinstance(self.cwd, str) or not self.cwd:
            raise ValueError("cwd must be a non-empty string")
        if isinstance(self.timeout_seconds, bool) or not isinstance(
            self.timeout_seconds, (int, float)
        ) or self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        object.__setattr__(self, "test_paths", paths)


@dataclass(frozen=True)
class VerificationResult:
    returncode: int | None
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False

    @property
    def succeeded(self) -> bool:
        return not self.timed_out and self.returncode == 0
