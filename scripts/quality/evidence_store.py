"""V5-03: verification evidence bound to a full identity.

Schema v2 inputs must carry: repository, project_id, task_id, commit_sha,
source_tree_hash, dirty_identity, dependency_hash, environment_hash,
command_hash, policy_version.  Evidence must carry a real exit_code.
Legacy (pre-v2) files are preserved but never auto-replayed as PASS; use
load_legacy() for read-only inspection.  A top-level head that disagrees
with a nested v4 head is a mismatch -> fail-closed (None).
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

IDENTITY_FIELDS = (
    "repository", "project_id", "task_id", "commit_sha", "source_tree_hash",
    "dirty_identity", "dependency_hash", "environment_hash", "command_hash",
    "policy_version",
)
SCHEMA_VERSION = 2


def validate_inputs(inputs: dict) -> None:
    if not isinstance(inputs, dict):
        raise TypeError("evidence inputs must be a dict")
    missing = [f for f in IDENTITY_FIELDS if not str(inputs.get(f) or "").strip()]
    if missing:
        raise ValueError(f"evidence identity missing fields: {missing}")


def validate_evidence(evidence: dict) -> None:
    if not isinstance(evidence, dict) or not isinstance(evidence.get("exit_code"), int):
        raise TypeError("evidence requires a real integer exit_code")


class EvidenceStore:
    def __init__(self, root: Path):
        self.root = Path(root)

    def _key(self, inputs: dict) -> str:
        return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()

    @staticmethod
    def _passed(evidence: dict) -> bool:
        return isinstance(evidence, dict) and evidence.get("exit_code") == 0

    def record(self, inputs: dict, evidence: dict) -> dict:
        validate_inputs(inputs)
        validate_evidence(evidence)
        self.root.mkdir(parents=True, exist_ok=True)
        payload = {"schema_version": SCHEMA_VERSION, "inputs": inputs,
                   "evidence": evidence,
                   "status": "PASS" if self._passed(evidence) else "FAIL",
                   "exit_code": evidence["exit_code"],
                   "evidence_hash": hashlib.sha256(
                       json.dumps(evidence, sort_keys=True).encode()).hexdigest()}
        tmp = self.root / f"{self._key(inputs)}.tmp"
        tmp.write_text(json.dumps(payload, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, self.root / f"{self._key(inputs)}.json")
        return evidence

    def replay(self, inputs: dict) -> dict | None:
        try:
            validate_inputs(inputs)
        except (ValueError, TypeError):
            return None
        f = self.root / f"{self._key(inputs)}.json"
        if not f.exists():
            return None
        try:
            payload = json.loads(f.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None  # corrupt evidence is never PASS
        if payload.get("schema_version") != SCHEMA_VERSION:
            return None  # legacy records are never auto-replayed
        if payload.get("inputs") != inputs:
            return None
        if payload.get("status") != "PASS" or payload.get("exit_code") != 0:
            return None
        evidence = payload.get("evidence")
        if not isinstance(evidence, dict) or not self._passed(evidence):
            return None
        if payload.get("evidence_hash") != hashlib.sha256(
                json.dumps(evidence, sort_keys=True).encode()).hexdigest():
            return None  # tampered / corrupt
        return evidence

    def verify_or_replay(self, inputs: dict, runner) -> dict:
        stored = self.replay(inputs)
        if stored is not None:
            return stored
        evidence = runner()
        validate_evidence(evidence)
        return self.record(inputs, evidence)

    @staticmethod
    def load_legacy(path: Path) -> dict | None:
        """Read-only legacy (v3/v4) inspection. Never a PASS verdict.

        Returns the parsed record annotated with ``legacy_head`` only when
        top-level and nested heads agree (or only one exists) and the
        evidence hash matches.  Mismatched heads -> None (fail-closed).
        """
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None
        if not isinstance(data, dict):
            return None
        top = data.get("head")
        nested = data.get("v4", {}).get("head") if isinstance(data.get("v4"), dict) else None
        if top and nested and top != nested:
            return None
        evidence = data.get("evidence")
        if (isinstance(evidence, dict) and data.get("evidence_hash") is not None
                and data["evidence_hash"] != hashlib.sha256(
                    json.dumps(evidence, sort_keys=True).encode()).hexdigest()):
            return None
        out = dict(data)
        out["legacy"] = True
        out["legacy_head"] = top or nested
        return out
