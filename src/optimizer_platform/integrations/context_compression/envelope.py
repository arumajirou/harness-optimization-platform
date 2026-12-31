"""Canonical execution envelope for terminal output optimization (E1).

One validated record binds an executed command to its raw outputs, the
transformation provenance chain, token/byte accounting, and retrieval
references.  Design rules (see tests/unit/integrations/
test_context_compression_envelope.py):

* argv-only command identity — shell strings and metacharacters are rejected;
* exit code, signal and timeout status are never mutable after construction;
* raw stdout/stderr stay in the envelope untouched; transformations produce a
  separate transformed view referenced by digest;
* every transformation appends a :class:`TransformationRecord` with hook
  identity, revision and input/output SHA-256; re-recording an identical
  transformation is flagged ``duplicate`` and never double-compresses;
* unmeasured token counts stay ``None`` — zero is a measurement, not a default.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

_SHELL_METACHARS = re.compile(r"[;|&$`><\n\r]")


class EnvelopeError(ValueError):
    """Raised when the envelope contract is violated."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _check_command_identity(name: str, value: Any) -> tuple[str, ...]:
    if isinstance(value, str) or not isinstance(value, (tuple, list)):
        raise EnvelopeError(f"{name} must be an argv tuple, not a shell string")
    if not value:
        raise EnvelopeError(f"{name} must not be empty")
    for part in value:
        if not isinstance(part, str) or not part:
            raise EnvelopeError(f"{name} parts must be non-empty strings")
        if _SHELL_METACHARS.search(part):
            raise EnvelopeError(f"{name} part contains shell metacharacters: {part!r}")
    return tuple(value)


@dataclass(frozen=True)
class TransformationRecord:
    hook: str
    revision: str
    input_sha256: str
    output_sha256: str
    output_type: str
    transformed: bytes
    duplicate: bool = False


@dataclass
class ExecutionEnvelope:
    run_id: str
    original_command: tuple[str, ...]
    executed_command: tuple[str, ...]
    cwd_identity: str
    exit_code: int | None
    signal: int | None
    timed_out: bool
    duration_s: float
    stdout: bytes
    stderr: bytes
    _transformations: list[TransformationRecord] = field(default_factory=list, repr=False)
    _original_tokens: int | None = None
    _transformed_tokens: int | None = None

    def __post_init__(self) -> None:
        if not self.run_id or not isinstance(self.run_id, str):
            raise EnvelopeError("run_id is required")
        object.__setattr__(self, "original_command", _check_command_identity("original_command", self.original_command))
        object.__setattr__(self, "executed_command", _check_command_identity("executed_command", self.executed_command))
        if not self.cwd_identity:
            raise EnvelopeError("cwd_identity is required")
        if self.exit_code is None and self.signal is None and not self.timed_out:
            raise EnvelopeError("envelope must record exit_code, signal or timeout status")
        if self.duration_s < 0:
            raise EnvelopeError("duration_s must not be negative")

    # -- raw accessors -----------------------------------------------------
    def raw_stdout_sha256(self) -> str:
        return _sha256(self.stdout)

    def raw_stderr_sha256(self) -> str:
        return _sha256(self.stderr)

    # -- transformed view --------------------------------------------------
    def _live(self) -> list[TransformationRecord]:
        return [r for r in self._transformations if not r.duplicate]

    def transformed_stdout(self) -> bytes:
        live = self._live()
        return live[-1].transformed if live else self.stdout

    def transformed_stdout_sha256(self) -> str:
        return _sha256(self.transformed_stdout())

    @property
    def transformation_history(self) -> tuple[TransformationRecord, ...]:
        return tuple(self._transformations)

    def record_transformation(self, hook: str, revision: str, transformed: bytes, output_type: str) -> TransformationRecord:
        if not hook or not revision:
            raise EnvelopeError("hook and revision are required")
        input_sha = self.transformed_stdout_sha256()
        output_sha = _sha256(transformed)
        for existing in self._live():
            # Idempotency: the same transformation (hook+revision+output type)
            # that already produced this exact output is a no-op, even when the
            # chained input digest advanced in the meantime.
            if (
                existing.hook == hook
                and existing.revision == revision
                and existing.output_type == output_type
                and existing.output_sha256 == output_sha
            ):
                duplicate = TransformationRecord(hook, revision, input_sha, output_sha, output_type, transformed, duplicate=True)
                self._transformations.append(duplicate)
                return duplicate
        record = TransformationRecord(hook, revision, input_sha, output_sha, output_type, transformed)
        self._transformations.append(record)
        return record

    # -- accounting --------------------------------------------------------
    def set_token_counts(self, original_tokens: int | None, transformed_tokens: int | None) -> None:
        for name, value in (("original_tokens", original_tokens), ("transformed_tokens", transformed_tokens)):
            if value is None or (isinstance(value, int) and value <= 0):
                raise EnvelopeError(f"{name} must be a positive measured token count, got {value!r}")
        self._original_tokens = original_tokens
        self._transformed_tokens = transformed_tokens

    @property
    def original_tokens(self) -> int | None:
        return self._original_tokens

    @property
    def transformed_tokens(self) -> int | None:
        return self._transformed_tokens

    def validate(self, transformed_bytes: int | None = None) -> None:
        if transformed_bytes is not None and transformed_bytes != len(self.transformed_stdout()):
            raise EnvelopeError(
                f"transformed_bytes {transformed_bytes} != actual {len(self.transformed_stdout())}"
            )
        if (
            self._original_tokens is not None
            and self._transformed_tokens is not None
            and (self._original_tokens <= 0 or self._transformed_tokens <= 0)
        ):
            raise EnvelopeError("token accounting must be positive when set")

    # -- serialization -----------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "original_command": list(self.original_command),
            "executed_command": list(self.executed_command),
            "cwd_identity": self.cwd_identity,
            "exit_code": self.exit_code,
            "signal": self.signal,
            "timed_out": self.timed_out,
            "duration_s": self.duration_s,
            "stdout_hex": self.stdout.hex(),
            "stderr_hex": self.stderr.hex(),
            "original_tokens": self._original_tokens,
            "transformed_tokens": self._transformed_tokens,
            "transformations": [
                {
                    "hook": r.hook,
                    "revision": r.revision,
                    "input_sha256": r.input_sha256,
                    "output_sha256": r.output_sha256,
                    "output_type": r.output_type,
                    "transformed_hex": r.transformed.hex(),
                    "duplicate": r.duplicate,
                }
                for r in self._transformations
            ],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ExecutionEnvelope:
        try:
            env = cls(
                run_id=data["run_id"],
                original_command=tuple(data["original_command"]),
                executed_command=tuple(data["executed_command"]),
                cwd_identity=data["cwd_identity"],
                exit_code=data.get("exit_code"),
                signal=data.get("signal"),
                timed_out=bool(data.get("timed_out", False)),
                duration_s=float(data["duration_s"]),
                stdout=bytes.fromhex(data["stdout_hex"]),
                stderr=bytes.fromhex(data["stderr_hex"]),
            )
        except KeyError as exc:
            raise EnvelopeError(f"envelope missing field: {exc}") from exc
        for item in data.get("transformations", ()):
            env._transformations.append(
                TransformationRecord(
                    hook=item["hook"],
                    revision=item["revision"],
                    input_sha256=item["input_sha256"],
                    output_sha256=item["output_sha256"],
                    output_type=item["output_type"],
                    transformed=bytes.fromhex(item["transformed_hex"]),
                    duplicate=bool(item.get("duplicate", False)),
                )
            )
        env._original_tokens = data.get("original_tokens")
        env._transformed_tokens = data.get("transformed_tokens")
        return env