"""Deterministic fake adapter for the compression audit CLI.

This adapter is deliberately explicit about being a test double.  It does not
claim that any third-party compression algorithm was executed.
"""

from __future__ import annotations

from pathlib import Path

from optimizer_platform.integrations.context_compression.audit import CandidateSpec
from optimizer_platform.integrations.context_compression.runner import CommandResult

_FAKE_HEADER = (
    b"TASK-123\n"
    b"ERROR: login failed\n"
    b"Traceback (most recent call last):\n"
    b'  File "app.py", line 42, in login\n'
)
FAKE_BASELINE = (
    _FAKE_HEADER
    + b"noise-line "
    + b"x" * 80
    + b"\n"
    + (b"noise-line " + b"x" * 80 + b"\n") * 39
)
FAKE_CANDIDATE = _FAKE_HEADER + b"[...] repetitive output omitted\n"


class FakeCompressionAdapter:
    """Return scripted bytes while preserving the real result contract."""

    def __init__(
        self,
        output: bytes,
        *,
        recovered: bytes | None = None,
        returncode: int = 0,
        timed_out: bool = False,
        output_capped: bool = False,
    ) -> None:
        self.output = bytes(output)
        self.recovered = None if recovered is None else bytes(recovered)
        self.returncode = returncode
        self.timed_out = timed_out
        self.output_capped = output_capped
        self._run_count = 0

    def compress(self, baseline: bytes, work_dir: Path) -> CommandResult:
        del baseline  # The scripted output is intentionally independent.
        self._run_count += 1
        raw_dir = Path(work_dir) / "raw"
        raw_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        stdout_path = raw_dir / f"stdout-{self._run_count}.bin"
        stderr_path = raw_dir / f"stderr-{self._run_count}.bin"
        stdout_path.write_bytes(self.output)
        stderr_path.write_bytes(b"")
        return CommandResult(
            returncode=self.returncode,
            stdout=self.output,
            stderr=b"",
            stdout_path=stdout_path,
            stderr_path=stderr_path,
            duration_seconds=0.0,
            timed_out=self.timed_out,
            output_capped=self.output_capped,
        )

    def retrieve(self, candidate: bytes, baseline: bytes, work_dir: Path) -> bytes:
        del candidate, work_dir
        if self.recovered is None:
            raise NotImplementedError("fake retrieval was not scripted")
        return self.recovered


def fake_candidate_spec() -> CandidateSpec:
    """Describe the fake fixture without presenting it as a real OSS candidate."""

    return CandidateSpec(
        name="fake",
        url="https://example.invalid/context-compression-fake",
        commit="0" * 40,
        license="NOT_APPLICABLE",
        must_keep={
            "task_id": b"TASK-123",
            "error": b"ERROR: login failed",
            "traceback": b"Traceback (most recent call last):",
        },
        retrievable=True,
        executable=True,
        status="NOT_RUN",
        reason="deterministic fake adapter; no third-party code executed",
    )
