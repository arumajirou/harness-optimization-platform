"""Pytest verifier backed by an injected Sandbox port."""

from __future__ import annotations

import sys

from optimizer_platform.contracts.capabilities import AdapterCapabilities
from optimizer_platform.contracts.sandbox import SandboxRequest
from optimizer_platform.contracts.verification import (
    VerificationRequest,
    VerificationResult,
)


class PytestVerifier:
    def __init__(self, sandbox, python_executable: str | None = None) -> None:
        self._sandbox = sandbox
        self._python_executable = python_executable or sys.executable
        if not self._python_executable:
            raise ValueError("python_executable must be non-empty")

    def capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities()

    def verify(self, request: VerificationRequest) -> VerificationResult:
        command = (
            self._python_executable,
            "-m",
            "pytest",
            "-q",
            "-o",
            "addopts=",
            *request.test_paths,
        )
        result = self._sandbox.run(
            SandboxRequest(
                command=command,
                cwd=request.cwd,
                timeout_seconds=request.timeout_seconds,
            )
        )
        return VerificationResult(
            returncode=result.returncode,
            stdout=result.stdout,
            stderr=result.stderr,
            timed_out=result.timed_out,
        )
