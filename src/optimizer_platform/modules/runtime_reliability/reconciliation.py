"""C5 — Configuration Reconciliation: detect drift between client configs,
router catalogue and the loaded model identity. propose_fix NEVER overwrites
the original; backup + candidate are written with SHA256 evidence."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from .identity import ModelIdentity


@dataclass(frozen=True)
class DriftFinding:
    kind: str
    detail: str

    def safe_detail(self) -> str:
        return self.detail.replace("\n", "\\n").replace("\r", "\\r")


@dataclass(frozen=True)
class FixProposal:
    backup_path: Path
    backup_sha256: str
    candidate_path: Path


def detect_drift(
    hermes_model: str,
    hermes_context: int,
    opencode_model: str,
    router_models: list[dict],
    loaded_identity: ModelIdentity,
) -> list[DriftFinding]:
    findings: list[DriftFinding] = []
    if hermes_context != loaded_identity.context_window:
        findings.append(
            DriftFinding(
                "context_mismatch",
                f"hermes context {hermes_context} != loaded {loaded_identity.context_window}",
            )
        )
    for client, model in (("hermes", hermes_model), ("opencode", opencode_model)):
        if model != loaded_identity.model_id:
            findings.append(
                DriftFinding(
                    "client_model_mismatch",
                    f"{client} default {model} != loaded {loaded_identity.model_id}",
                )
            )
    router_ids = {m.get("id") for m in router_models}
    if loaded_identity.model_id not in router_ids:
        findings.append(
            DriftFinding(
                "router_missing_model",
                f"loaded {loaded_identity.model_id} absent from router catalogue",
            )
        )
    return findings


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def propose_fix(
    original_config: Path,
    candidate: dict,
    backup_dir: Path,
) -> FixProposal:
    original_config = Path(original_config).resolve()
    backup_dir = Path(backup_dir).resolve()
    parent = original_config.parent
    if backup_dir != parent and parent not in backup_dir.parents:
        raise ValueError(f"backup_dir {backup_dir} escapes original config parent {parent}")
    backup_dir.mkdir(parents=True, exist_ok=True)
    original_text = original_config.read_text()
    backup_path = backup_dir / (original_config.name + ".bak-reliability")
    backup_path.write_text(original_text)
    candidate_path = backup_dir / (original_config.name + ".candidate")
    candidate_path.write_text(json.dumps(candidate, indent=2, sort_keys=True))
    return FixProposal(
        backup_path=backup_path,
        backup_sha256=_sha256_text(original_text),
        candidate_path=candidate_path,
    )