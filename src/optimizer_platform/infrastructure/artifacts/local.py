"""Content-addressed local artifact storage."""

from __future__ import annotations

import hashlib
import os
import re
import uuid
from pathlib import Path

_REFERENCE = re.compile(r"[0-9a-f]{64}")


class LocalArtifactStore:
    """Store immutable byte payloads below a caller-selected local directory."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def put(self, payload: bytes) -> str:
        if not isinstance(payload, bytes):
            raise TypeError("artifact payload must be bytes")
        reference = hashlib.sha256(payload).hexdigest()
        destination = self.root / reference
        if destination.exists():
            return reference
        temporary = self.root / f".{reference}.{uuid.uuid4().hex}.tmp"
        try:
            temporary.write_bytes(payload)
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
        return reference

    def get(self, reference: str) -> bytes:
        if not isinstance(reference, str) or _REFERENCE.fullmatch(reference) is None:
            raise ValueError("invalid artifact reference")
        try:
            return (self.root / reference).read_bytes()
        except FileNotFoundError as exc:
            raise KeyError(reference) from exc
