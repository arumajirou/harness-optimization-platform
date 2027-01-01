"""Evidence integrity: SHA256SUMS manifests for evidence directories.
verify_manifest reports tampered and missing files so audit trails cannot be
altered silently."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

_SIGNED_FORMAT = "runtime-evidence-manifest-v1"
_SIGNING_DOMAIN = b"runtime-evidence-manifest-v1\0"


@dataclass(frozen=True)
class EvidenceTrustStore:
    """Externally managed Ed25519 public keys and revocations.

    Keys are raw 32-byte Ed25519 public keys. Keep this store outside the
    evidence directory and repository. ``revoked_key_ids`` must be updated
    from the operator's trust source during key rotation or compromise.
    """

    public_keys: Mapping[str, bytes]
    revoked_key_ids: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        if any(
            not isinstance(key_id, str) or not key_id
            or not isinstance(public_key, bytes) or len(public_key) != 32
            for key_id, public_key in self.public_keys.items()
        ):
            raise ValueError("trust store keys must be named raw 32-byte Ed25519 public keys")
        if any(not isinstance(key_id, str) or not key_id for key_id in self.revoked_key_ids):
            raise ValueError("revoked key IDs must be non-empty strings")


def _canonical_json(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _read_regular(path: Path) -> bytes:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as stream:
        return stream.read()


def _atomic_write(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def sign_manifest(
    paths: list[Path],
    manifest_path: Path,
    private_key: Ed25519PrivateKey,
    *,
    key_id: str,
    sequence: int,
    signature_path: Path | None = None,
) -> None:
    """Write a canonical manifest and detached Ed25519 signature.

    The caller supplies a private key from an external signer or protected
    secret store. This function never persists key material. Sequence numbers
    must be monotonically advanced by the external signing workflow.
    """
    if not key_id or type(sequence) is not int or sequence < 1:
        raise ValueError("key_id and a positive sequence are required")
    manifest_path = Path(manifest_path)
    base = manifest_path.parent.resolve()
    entries: list[dict[str, str]] = []
    for item in paths:
        candidate = Path(item)
        candidate = candidate if candidate.is_absolute() else base / candidate
        try:
            relative = candidate.absolute().relative_to(base)
        except ValueError as exc:
            raise ValueError(f"evidence path escapes manifest directory: {item}") from exc
        rel = relative.as_posix()
        entries.append({"path": rel, "sha256": _sha256_beneath(base, relative)})
    entries.sort(key=lambda entry: entry["path"])
    if not entries or len({entry["path"] for entry in entries}) != len(entries):
        raise ValueError("signed manifests require unique artifact entries")
    body = {
        "format": _SIGNED_FORMAT,
        "key_id": key_id,
        "sequence": sequence,
        "entries": entries,
    }
    manifest_bytes = _canonical_json(body)
    signature = private_key.sign(_SIGNING_DOMAIN + manifest_bytes)
    detached = _canonical_json(
        {"format": _SIGNED_FORMAT, "key_id": key_id, "signature": base64.b64encode(signature).decode("ascii")}
    )
    _atomic_write(manifest_path, manifest_bytes)
    _atomic_write(signature_path or manifest_path.with_suffix(manifest_path.suffix + ".sig"), detached)


def verify_authenticated_manifest(
    manifest_path: Path,
    trust_store: EvidenceTrustStore,
    *,
    signature_path: Path | None = None,
    expected_entries: set[str] | None = None,
    minimum_sequence: int | None = None,
) -> list[str]:
    """Verify signed evidence; never falls back to the legacy SHA256 format.

    ``minimum_sequence`` and ``expected_entries`` come from an independently
    protected inventory/checkpoint. Without them, signatures authenticate a
    manifest's contents but cannot prove that the signer included every
    expected artifact or that the manifest is the newest one.
    """
    manifest_path = Path(manifest_path)
    signature_path = signature_path or manifest_path.with_suffix(manifest_path.suffix + ".sig")
    try:
        manifest_bytes = _read_regular(manifest_path)
    except OSError as exc:
        return [f"unreadable-manifest: {exc}"]
    try:
        signature_bytes = _read_regular(signature_path)
    except OSError as exc:
        return [f"missing-signature: {exc}"]
    try:
        body = json.loads(manifest_bytes)
        detached = json.loads(signature_bytes)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return [f"malformed: {exc}"]
    if not isinstance(body, dict) or not isinstance(detached, dict):
        return ["malformed: signed manifest and signature must be objects"]
    if body.get("format") != _SIGNED_FORMAT or detached.get("format") != _SIGNED_FORMAT:
        return ["malformed: unsupported signed evidence format"]
    if manifest_bytes != _canonical_json(body) or signature_bytes != _canonical_json(detached):
        return ["noncanonical: signed evidence serialization differs"]
    key_id = body.get("key_id")
    sequence = body.get("sequence")
    entries = body.get("entries")
    if not isinstance(key_id, str) or not key_id or type(sequence) is not int or sequence < 1:
        return ["malformed: invalid key_id or sequence"]
    if minimum_sequence is not None and sequence < minimum_sequence:
        return [f"rollback: sequence {sequence} is below trusted minimum {minimum_sequence}"]
    if key_id in trust_store.revoked_key_ids:
        return [f"revoked-key: {key_id}"]
    public_bytes = trust_store.public_keys.get(key_id)
    if public_bytes is None:
        return [f"untrusted-key: {key_id}"]
    if detached.get("key_id") != key_id:
        return ["signature-invalid: key id mismatch"]
    encoded = detached.get("signature")
    if not isinstance(encoded, str):
        return ["signature-invalid: missing signature bytes"]
    try:
        signature = base64.b64decode(encoded, validate=True)
        public_key = Ed25519PublicKey.from_public_bytes(public_bytes)
        public_key.verify(signature, _SIGNING_DOMAIN + manifest_bytes)
    except (TypeError, ValueError, InvalidSignature) as exc:
        return [f"signature-invalid: {type(exc).__name__}"]
    if not isinstance(entries, list) or not entries:
        return ["empty: signed manifest has no entries"]
    paths: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"path", "sha256"}:
            return ["malformed: invalid artifact entry"]
        rel = entry["path"]
        digest = entry["sha256"]
        if not isinstance(rel, str) or not isinstance(digest, str):
            return ["malformed: invalid artifact entry fields"]
        relative = Path(rel)
        if relative.is_absolute() or not relative.parts or any(part in ("", ".", "..") for part in relative.parts):
            return [f"escape: {rel!r}"]
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            return [f"malformed: invalid digest for {rel}"]
        paths.append(rel)
    if paths != sorted(paths) or len(paths) != len(set(paths)):
        return ["malformed: artifact entries must be uniquely sorted"]
    problems: list[str] = []
    if expected_entries is not None:
        manifest_set = set(paths)
        for rel in sorted(expected_entries - manifest_set):
            problems.append(f"inventory-missing: {rel}")
        for rel in sorted(manifest_set - expected_entries):
            problems.append(f"inventory-unexpected: {rel}")
    base = manifest_path.parent.resolve()
    for entry in entries:
        rel = entry["path"]
        try:
            actual = _sha256_beneath(base, Path(rel))
        except FileNotFoundError:
            problems.append(f"missing: {rel}")
            continue
        except OSError:
            problems.append(f"escape: {rel!r}")
            continue
        if actual != entry["sha256"]:
            problems.append(f"tampered: {rel}")
    return problems


def _sha256_beneath(base: Path, relative: Path) -> str:
    """Hash a regular file without following any path-component symlink."""
    parts = relative.parts
    if relative.is_absolute() or not parts or any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"unsafe evidence path: {relative}")
    dir_fd = os.open(base, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
    try:
        for part in parts[:-1]:
            next_fd = os.open(
                part,
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
                dir_fd=dir_fd,
            )
            os.close(dir_fd)
            dir_fd = next_fd
        fd = os.open(parts[-1], os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=dir_fd)
        with os.fdopen(fd, "rb") as fh:
            h = hashlib.sha256()
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
            return h.hexdigest()
    finally:
        os.close(dir_fd)


def write_manifest(paths: list[Path], manifest_path: Path) -> None:
    manifest_path = Path(manifest_path)
    base = manifest_path.parent.resolve()
    lines = []
    for p in sorted(paths):
        target = Path(p).resolve()
        if not target.is_relative_to(base):
            raise ValueError(f"evidence path escapes manifest directory: {p}")
        relative = target.relative_to(base)
        lines.append(f"{_sha256_beneath(base, relative)}  {relative}")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{manifest_path.name}.", dir=base)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp:
            os.fchmod(tmp.fileno(), 0o600)
            tmp.write("\n".join(lines) + "\n")
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_name, manifest_path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def verify_manifest(manifest_path: Path) -> list[str]:
    """Returns a list of problem strings ([] when the manifest is intact).

    Entries whose relative path escapes the manifest directory (``..``,
    absolute paths, symlink tricks) are reported as ``escape:`` and never
    followed — a tampered manifest cannot read outside the evidence tree."""
    manifest_path = Path(manifest_path)
    base = manifest_path.parent.resolve()
    problems: list[str] = []
    try:
        fd = os.open(manifest_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "r", encoding="utf-8") as manifest:
            entries = manifest.read().splitlines()
    except OSError as exc:
        return [f"unreadable: {exc}"]
    if not any(line.strip() for line in entries):
        return ["empty: manifest has no entries"]
    for raw in entries:
        raw = raw.strip()
        if not raw:
            continue
        digest, _, rel = raw.partition("  ")
        if rel and (rel.startswith("/") or ".." in Path(rel).parts):
            problems.append(f"escape: {rel!r}")
            continue
        if not re.fullmatch(r"[0-9a-fA-F]{64}", digest) or not rel:
            problems.append(f"malformed: {raw!r}")
            continue
        relative = Path(rel)
        target = (base / relative).resolve()
        if not target.is_relative_to(base):
            problems.append(f"escape: {rel!r}")
            continue
        try:
            actual = _sha256_beneath(base, relative)
        except FileNotFoundError:
            problems.append(f"missing: {rel}")
            continue
        except OSError:
            problems.append(f"escape: {rel!r}")
            continue
        if actual != digest:
            problems.append(f"tampered: {rel}")
    return problems
