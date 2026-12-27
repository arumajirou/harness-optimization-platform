"""Local subprocess sandbox; no container runtime or shell is required."""

from __future__ import annotations

import subprocess

from optimizer_platform.contracts.capabilities import AdapterCapabilities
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
