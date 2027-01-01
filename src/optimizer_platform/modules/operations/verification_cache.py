"""SHA-bound verification evidence cache (v2.1 §B integration).

Domain is stdlib-only (mirrors runtime_verification.py): a frozen
``CacheKey`` over every relevant input (git SHA, dependency-lock hash,
python/tool versions, test selection, test config, environment fingerprint,
scanner config, input-file hashes), an injected ``CacheStore`` port, and
fail-closed service semantics:

- reuse only when the full key fingerprint matches (any change → miss);
- a FAILED entry never satisfies ``expect=PASSED``;
- envelope payload digest detects tampering (CorruptionError);
- provenance (recorded_at, python, platform, pid) is stored per entry;
- hits carry an auditable explanation.

``FileCacheStore`` is the default adapter: atomic tmp+replace writes under an
exclusive flock (concurrent-writer safe). Storage lifecycle: entries live
under the store root; nothing is evicted automatically (stale keys are
unreachable by construction — invalidation is implicit in the fingerprint).
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Protocol

try:
    import fcntl
except ImportError:  # pragma: no cover (non-POSIX fallback: best-effort lock)
    fcntl = None  # type: ignore[assignment]


class CacheStatus(str, Enum):
    PASSED = "passed"
    FAILED = "failed"
    SKIPPED = "skipped"
    NOT_RUN = "not_run"
    STALE = "stale"


KEY_FIELDS = (
    "git_sha",
    "lock_sha256",
    "python_version",
    "tool_versions",
    "test_selection",
    "test_config_sha256",
    "env_fingerprint",
    "scanner_config_sha256",
    "input_file_hashes",
)


@dataclass(frozen=True)
class CacheKey:
    """Every input that may invalidate a cached verification result."""

    git_sha: str
    lock_sha256: str
    python_version: str
    tool_versions: str
    test_selection: str
    test_config_sha256: str
    env_fingerprint: str
    scanner_config_sha256: str
    input_file_hashes: str

    def as_dict(self) -> dict[str, str]:
        return {name: getattr(self, name) for name in KEY_FIELDS}

    def fingerprint(self) -> str:
        canonical = json.dumps(self.as_dict(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()


class CorruptionError(RuntimeError):
    """Raised when a stored envelope's payload digest does not match."""


@dataclass(frozen=True)
class CacheEntry:
    status: CacheStatus
    provenance: dict
    payload: dict
    key_fingerprint: str


class CacheStore(Protocol):
    """Persistence port; implementations must be atomic per write."""

    def read(self, fingerprint: str) -> dict | None: ...

    def write(self, fingerprint: str, envelope: dict) -> None: ...


class FileCacheStore:
    """Default adapter: JSON envelopes under a root dir, flock-guarded."""

    def __init__(self, root: Path) -> None:
        self._root = Path(root)

    def _lock(self):
        self._root.mkdir(parents=True, exist_ok=True)
        fh = (self._root / ".lock").open("a+")
        if fcntl is not None:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        return fh

    def _path(self, fingerprint: str) -> Path:
        return self._root / f"{fingerprint}.json"

    def read(self, fingerprint: str) -> dict | None:
        target = self._path(fingerprint)
        if not target.exists():
            return None
        fh = self._lock()
        try:
            return json.loads(target.read_text())
        finally:
            if fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            fh.close()

    def write(self, fingerprint: str, envelope: dict) -> None:
        target = self._path(fingerprint)
        fh = self._lock()
        try:
            tmp = target.with_suffix(f".tmp{os.getpid()}")
            tmp.write_text(json.dumps(envelope, indent=2))
            os.replace(tmp, target)  # atomic on POSIX
        finally:
            if fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            fh.close()


def _payload_digest(payload: dict) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


class VerificationCacheService:
    """Fail-closed record/check service over an injected store."""

    def __init__(self, store: CacheStore) -> None:
        self._store = store

    def record(self, key: CacheKey, status: CacheStatus | str) -> None:
        try:
            resolved = CacheStatus(status)
        except ValueError:
            raise ValueError(
                f"status must be one of {[s.value for s in CacheStatus]}, got {status!r}"
            ) from None
        payload = key.as_dict()
        envelope = {
            "payload": payload,
            "payload_sha256": _payload_digest(payload),
            "status": resolved.value,
            "provenance": {
                "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "python": platform.python_version(),
                "platform": platform.platform(),
                "recorder_pid": os.getpid(),
            },
        }
        self._store.write(key.fingerprint(), envelope)

    def check(
        self, key: CacheKey, expect: CacheStatus | str | None = None
    ) -> CacheEntry | None:
        envelope = self._store.read(key.fingerprint())
        if envelope is None:
            return None
        payload = envelope.get("payload", {})
        if _payload_digest(payload) != envelope.get("payload_sha256"):
            raise CorruptionError("cache envelope payload digest mismatch")
        try:
            status = CacheStatus(envelope.get("status"))
        except ValueError:
            raise CorruptionError(f"cache envelope has invalid status: {envelope.get('status')!r}") from None
        if expect is not None and status is not CacheStatus(expect):
            return None
        return CacheEntry(
            status=status,
            provenance=envelope.get("provenance", {}),
            payload=payload,
            key_fingerprint=key.fingerprint(),
        )

    def explain_hit(self, entry: CacheEntry) -> str:
        """Auditable explanation of why a hit was accepted."""
        matched = ", ".join(f"{name}={entry.payload.get(name)}" for name in KEY_FIELDS)
        return (
            f"cache hit {entry.key_fingerprint[:12]} status={entry.status.value} "
            f"recorded_at={entry.provenance.get('recorded_at')} matched[{matched}]"
        )