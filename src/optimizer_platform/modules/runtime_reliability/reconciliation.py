"""C5 — Configuration Reconciliation: detect drift between client configs,
router catalogue and the loaded model identity. propose_fix NEVER overwrites
the original; backup + candidate are written with SHA256 evidence."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path

from .identity import IdentityMismatch, ModelIdentity, assert_identity_match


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
    expected_router_endpoint: str | None = None,
    hermes_endpoint: str | None = None,
    opencode_endpoint: str | None = None,
    client_identities: dict[str, ModelIdentity] | None = None,
    router_identities: list[ModelIdentity] | None = None,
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
        elif client not in (client_identities or {}):
            findings.append(
                DriftFinding("client_identity_unavailable", f"{client}: full model identity was not supplied")
            )
    if expected_router_endpoint is not None:
        for client, endpoint in (("hermes", hermes_endpoint), ("opencode", opencode_endpoint)):
            if endpoint is None:
                findings.append(DriftFinding("endpoint_unavailable", f"{client}: endpoint was not supplied"))
            elif endpoint.rstrip("/") != expected_router_endpoint.rstrip("/"):
                findings.append(
                    DriftFinding("endpoint_mismatch", f"{client} endpoint {endpoint} != expected {expected_router_endpoint}")
                )
    for client, identity in (client_identities or {}).items():
        try:
            assert_identity_match(identity, loaded_identity)
        except IdentityMismatch as exc:
            findings.append(DriftFinding("client_identity_mismatch", f"{client}: {', '.join(exc.fields)}"))
    router_ids = {m.get("id") for m in router_models}
    if loaded_identity.model_id not in router_ids:
        findings.append(
            DriftFinding(
                "router_missing_model",
                f"loaded {loaded_identity.model_id} absent from router catalogue",
            )
        )
    elif not router_identities:
        findings.append(
            DriftFinding("router_identity_unavailable", "loaded router model has no full identity record")
        )
    for index, identity in enumerate(router_identities or []):
        try:
            assert_identity_match(identity, loaded_identity)
        except IdentityMismatch as exc:
            findings.append(
                DriftFinding("router_identity_mismatch", f"router[{index}]: {', '.join(exc.fields)}")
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
    unique = uuid.uuid4().hex
    backup_path = backup_dir / f"{original_config.name}.{unique}.bak-reliability"
    candidate_path = backup_dir / f"{original_config.name}.{unique}.candidate"
    _write_immutable(backup_path, original_text)
    _write_immutable(candidate_path, json.dumps(candidate, indent=2, sort_keys=True))
    return FixProposal(
        backup_path=backup_path,
        backup_sha256=_sha256_text(original_text),
        candidate_path=candidate_path,
    )


def _write_immutable(path: Path, text: str) -> None:
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            os.fchmod(fh.fileno(), 0o600)
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        # link is an atomic create-if-absent; it never follows a destination symlink.
        os.link(tmp_name, path, follow_symlinks=False)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
