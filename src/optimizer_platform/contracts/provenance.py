"""Hash-only provenance for model and tool calls."""

from __future__ import annotations

import re
from dataclasses import dataclass

_HASH = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class CallRecord:
    """A call identity with no raw prompt, output, or credential payload."""

    experiment_id: str
    execution_id: str
    kind: str
    adapter: str
    target_ref: str
    input_sha256: str
    output_sha256: str

    def __post_init__(self) -> None:
        for field in ("experiment_id", "execution_id", "adapter", "target_ref"):
            value = getattr(self, field)
            if not isinstance(value, str) or not value:
                raise ValueError(f"{field} must be a non-empty string")
        if self.kind not in {"model", "tool"}:
            raise ValueError("call kind must be model or tool")
        for field in ("input_sha256", "output_sha256"):
            value = getattr(self, field)
            if not isinstance(value, str) or _HASH.fullmatch(value) is None:
                raise ValueError(f"{field} must be a SHA-256 hex digest")

    def to_payload(self) -> dict[str, str]:
        return {
            "experiment_id": self.experiment_id,
            "execution_id": self.execution_id,
            "kind": self.kind,
            "adapter": self.adapter,
            "target_ref": self.target_ref,
            "input_sha256": self.input_sha256,
            "output_sha256": self.output_sha256,
        }
