"""UATEP v1.2 T-V12-03: sha256-bound append-only evidence store (stdlib only).

Each record hashes its canonical payload (sorted keys, compact separators);
verify_chain recomputes every hash and rejects tampering.
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from .router import RouteDecision


def _hash(payload: dict) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass(frozen=True)
class EvidenceRecord:
    ts: float
    category: str
    chosen: str
    policy_version: str
    probed: tuple[str, ...]
    used_fallback: bool
    exit_code: int
    stdout_sha256: str
    duration_ms: float
    record_sha256: str

    def canonical_payload(self) -> dict:
        return {
            "ts": self.ts,
            "category": self.category,
            "chosen": self.chosen,
            "policy_version": self.policy_version,
            "probed": list(self.probed),
            "used_fallback": self.used_fallback,
            "exit_code": self.exit_code,
            "stdout_sha256": self.stdout_sha256,
            "duration_ms": self.duration_ms,
        }


class EvidenceStore:
    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)

    def record(
        self,
        *,
        decision: RouteDecision,
        exit_code: int,
        stdout_sha256: str,
        duration_ms: float,
    ) -> EvidenceRecord:
        rec = EvidenceRecord(
            ts=time.time(),
            category=decision.category,
            chosen=decision.chosen,
            policy_version=decision.policy_version,
            probed=decision.probed,
            used_fallback=decision.used_fallback,
            exit_code=exit_code,
            stdout_sha256=stdout_sha256,
            duration_ms=duration_ms,
            record_sha256="",
        )
        digest = _hash(rec.canonical_payload())
        rec = EvidenceRecord(**{**asdict(rec), "record_sha256": digest})
        with self._path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({**rec.canonical_payload(), "record_sha256": digest}) + "\n")
        return rec

    def verify_chain(self) -> int:
        count = 0
        for lineno, line in enumerate(self._path.read_text(encoding="utf-8").splitlines(), 1):
            obj = json.loads(line)
            claimed = obj.pop("record_sha256", None)
            if claimed != _hash(obj):
                raise ValueError(f"evidence tamper detected at line {lineno}")
            count += 1
        return count