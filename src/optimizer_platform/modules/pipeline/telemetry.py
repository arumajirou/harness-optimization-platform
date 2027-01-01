"""AS06 telemetry and checkpointing: span overlap computation, secret
redaction, atomic checkpoint save/load with quarantine-on-resume.

Reuses the reasoning module's redaction pattern; no new dependencies.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from optimizer_platform.modules.reasoning.memory import _strip


@dataclass(frozen=True)
class Span:
    name: str
    kind: str  # "cpu" | "gpu" | "writer" | "none"
    start: float
    end: float


def spans_overlap(a: Span, b: Span) -> float:
    return max(0.0, min(a.end, b.end) - max(a.start, b.start))


def overlap_between(spans: list[Span], kind_a: str, kind_b: str) -> float:
    total = 0.0
    for a in spans:
        if a.kind != kind_a:
            continue
        for b in spans:
            if b.kind == kind_b:
                total += spans_overlap(a, b)
    return total


def redact(text: str) -> str:
    return _strip(text)


class CheckpointStore:
    """Atomic JSON checkpoints; running work is quarantined on resume so a
    restart never double-executes side effects."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def save(
        self, run_id: str, states: dict[str, str], spans: list[Span] | None = None
    ) -> None:
        payload = {
            "run_id": run_id,
            "states": states,
            "spans": [vars(s) for s in spans] if spans else [],
        }
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, tmp = tempfile.mkstemp(
            dir=self.path.parent, prefix=".ckpt-", suffix=".json"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)  # atomic on POSIX
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def load(self) -> dict | None:
        if not self.path.exists():
            return None
        return json.loads(self.path.read_text(encoding="utf-8"))

    def resume_states(self, payload: dict) -> dict[str, str]:
        """Running/verifying work at checkpoint time is quarantined, never
        resumed automatically; succeeded work is replayed as succeeded."""
        out: dict[str, str] = {}
        for tid, state in payload.get("states", {}).items():
            out[tid] = (
                "QUARANTINED"
                if state in ("RUNNING", "VERIFYING", "RETRY_WAIT")
                else state
            )
        return out
