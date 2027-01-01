"""§7: verification evidence bound to (task_id, source_tree_hash, dep_hash,
env_hash, command_hash, evidence hash).  Re-notifications with unchanged
inputs replay the stored evidence instead of re-running; safety hooks stay
enabled."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path


class EvidenceStore:
    def __init__(self, root: Path):
        self.root = Path(root)

    def _key(self, inputs: dict) -> str:
        blob = json.dumps(inputs, sort_keys=True).encode()
        return hashlib.sha256(blob).hexdigest()

    @staticmethod
    def _passed(evidence: dict) -> bool:
        if "rc" in evidence:
            return evidence["rc"] == 0
        if "exit_code" in evidence:
            return evidence["exit_code"] == 0
        if "status" in evidence:
            return str(evidence["status"]) == "PASS"
        return True

    def record(self, inputs: dict, evidence: dict) -> dict:
        key = self._key(inputs)
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.root / f"{key}.tmp"
        payload = {"inputs": inputs, "evidence": evidence,
                   "status": "PASS" if self._passed(evidence) else "FAIL",
                   "evidence_hash": hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()}
        tmp.write_text(json.dumps(payload, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, self.root / f"{key}.json")
        return evidence

    def replay(self, inputs: dict) -> dict | None:
        f = self.root / f"{self._key(inputs)}.json"
        if not f.exists():
            return None
        try:
            payload = json.loads(f.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None  # corrupt evidence is never PASS
        # F04: verify input identity and evidence hash before reuse.
        if payload.get("inputs") != inputs:
            return None
        if payload.get("status") != "PASS" or not self._passed(payload.get("evidence", {})):
            return None  # failed evidence is never replayed as PASS
        evidence = payload.get("evidence")
        if not isinstance(evidence, dict):
            return None
        recomputed = hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()
        if payload.get("evidence_hash") != recomputed:
            return None  # tampered/corrupt evidence
        return evidence

    def verify_or_replay(self, inputs: dict, runner) -> dict:
        """R07: duplicate hook notification with unchanged inputs replays the
        stored evidence and runs the verification 0 times; changed inputs run
        and record."""
        stored = self.replay(inputs)
        if stored is not None:
            return stored
        return self.record(inputs, runner())