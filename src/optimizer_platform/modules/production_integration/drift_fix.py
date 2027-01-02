"""Step B — client config drift detection + human-applied fix proposal (v2.0 Phase 5).

Mirrors PR#69 runtime_reliability/reconciliation.py propose_fix invariants:
the original config is NEVER overwritten; backup + candidate are written with
SHA256 evidence; backup_dir must not escape the original config's parent.
Applying the candidate is a human step behind the approval gate (Phase 6);
no automatic-write API is provided here.

Slots follow SESSION_POLICY_V2.md §1 (Default/Build/Plan/Thinking/Agent/
Subagent/Session/Fallback mapped to canonical Tier-2 ids).
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ClientConfig:
    client: str
    slots: dict[str, str]  # slot -> canonical id (as observed in actual config)


@dataclass(frozen=True)
class DriftFinding:
    client: str
    slot: str
    expected: str
    actual: str | None  # None = slot missing from the actual config


@dataclass(frozen=True)
class FixProposal:
    backup_path: Path
    backup_sha256: str
    candidate_path: Path
    candidate_sha256: str
    original_sha256: str


def detect_drift(
    expected: list[ClientConfig], actual: list[ClientConfig]
) -> list[DriftFinding]:
    """Per-client, per-slot comparison of expected vs observed canonical ids."""
    actual_by_client = {c.client: c.slots for c in actual}
    findings: list[DriftFinding] = []
    for exp in expected:
        actual_slots = actual_by_client.get(exp.client, {})
        for slot, expected_id in exp.slots.items():
            actual_id = actual_slots.get(slot)
            if actual_id != expected_id:
                findings.append(
                    DriftFinding(
                        client=exp.client, slot=slot, expected=expected_id, actual=actual_id
                    )
                )
    return findings


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def propose_fix(
    original_config: Path, fixed_text: str, backup_dir: Path
) -> FixProposal:
    """Write backup (original) + candidate (fixed) next to each other; original untouched."""
    original_config = Path(original_config).resolve()
    backup_dir = Path(backup_dir).resolve()
    parent = original_config.parent
    if backup_dir != parent and parent not in backup_dir.parents:
        raise ValueError(
            f"backup_dir {backup_dir} escapes original config parent {parent}"
        )
    backup_dir.mkdir(parents=True, exist_ok=True)
    original_text = original_config.read_text()
    backup_path = backup_dir / (original_config.name + ".bak-stepb")
    backup_path.write_text(original_text)
    candidate_path = backup_dir / (original_config.name + ".candidate")
    candidate_path.write_text(fixed_text)
    return FixProposal(
        backup_path=backup_path,
        backup_sha256=_sha256_text(original_text),
        candidate_path=candidate_path,
        candidate_sha256=_sha256_text(fixed_text),
        original_sha256=_sha256_text(original_text),
    )