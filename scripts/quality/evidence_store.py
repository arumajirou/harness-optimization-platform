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

    def record(self, inputs: dict, evidence: dict) -> dict:
        key = self._key(inputs)
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.root / f"{key}.tmp"
        payload = {"inputs": inputs, "evidence": evidence,
                   "evidence_hash": hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()}
        tmp.write_text(json.dumps(payload, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, self.root / f"{key}.json")
        return evidence

    def replay(self, inputs: dict) -> dict | None:
        f = self.root / f"{self._key(inputs)}.json"
        if not f.exists():
            return None
        return json.loads(f.read_text(encoding="utf-8"))["evidence"]

    def verify_or_replay(self, inputs: dict, runner) -> dict:
        """R07: duplicate hook notification with unchanged inputs replays the
        stored evidence and runs the verification 0 times; changed inputs run
        and record."""
        stored = self.replay(inputs)
        if stored is not None:
            return stored
        return self.record(inputs, runner())