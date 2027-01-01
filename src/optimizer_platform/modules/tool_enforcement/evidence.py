"""UATEP v1.2 T-V12-03 + judge N-02/N-03 remediation: sha256 hash-chained
append-only evidence store (stdlib only).

Each record hashes its canonical payload (sorted keys, compact separators)
AND links to the previous record via prev_hash; verify_chain recomputes every
hash and linkage, rejecting deletion, reordering, duplication, field tamper
and malformed lines (all raise ValueError "tamper").
Records carry chosen_path (probe-resolved realpath) per judge N-03.
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from .router import RouteDecision

GENESIS = "0" * 64


def _hash(payload: dict) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass(frozen=True)
class EvidenceRecord:
    ts: float
    category: str
    chosen: str
    chosen_path: str
    policy_version: str
    probed: tuple[str, ...]
    used_fallback: bool
    exit_code: int
    stdout_sha256: str
    duration_ms: float
    prev_hash: str
    record_sha256: str

    def canonical_payload(self) -> dict:
        return {
            "ts": self.ts,
            "category": self.category,
            "chosen": self.chosen,
            "chosen_path": self.chosen_path,
            "policy_version": self.policy_version,
            "probed": list(self.probed),
            "used_fallback": self.used_fallback,
            "exit_code": self.exit_code,
            "stdout_sha256": self.stdout_sha256,
            "duration_ms": self.duration_ms,
            "prev_hash": self.prev_hash,
        }


class EvidenceStore:
    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)

    def _last_hash(self) -> str:
        if not self._path.exists():
            return GENESIS
        lines = self._path.read_text(encoding="utf-8").splitlines()
        if not lines:
            return GENESIS
        try:
            obj = json.loads(lines[-1])
            return str(obj["record_sha256"])
        except (json.JSONDecodeError, KeyError) as exc:
            raise ValueError(f"evidence tamper detected: unreadable chain head ({exc})") from exc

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
            chosen_path=getattr(decision, "chosen_path", ""),
            policy_version=decision.policy_version,
            probed=decision.probed,
            used_fallback=decision.used_fallback,
            exit_code=exit_code,
            stdout_sha256=stdout_sha256,
            duration_ms=duration_ms,
            prev_hash=self._last_hash(),
            record_sha256="",
        )
        digest = _hash(rec.canonical_payload())
        rec = EvidenceRecord(**{**asdict(rec), "record_sha256": digest})
        with self._path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({**rec.canonical_payload(), "record_sha256": digest}) + "\n")
        return rec

    def verify_chain(self) -> int:
        expected_prev = GENESIS
        count = 0
        for lineno, line in enumerate(self._path.read_text(encoding="utf-8").splitlines(), 1):
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"evidence tamper detected at line {lineno}: malformed ({exc})") from exc
            claimed = obj.pop("record_sha256", None)
            if obj.get("prev_hash") != expected_prev:
                raise ValueError(f"evidence tamper detected at line {lineno}: chain linkage broken")
            if claimed != _hash(obj):
                raise ValueError(f"evidence tamper detected at line {lineno}: hash mismatch")
            expected_prev = str(claimed)
            count += 1
        return count