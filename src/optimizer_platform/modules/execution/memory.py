"""Small, local memory store with explicit split and secret boundaries.

This is a domain value store, not an optimizer context service.  It deliberately
rejects sensitive entries instead of silently redacting them into a different
meaning.  An optional JSON path provides local persistence without a database or
SDK dependency.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from pathlib import Path

_SENSITIVE_KEY = re.compile(r"(?i)(api[_-]?key|token|password|secret|credential)")
_SENSITIVE_TEXT = re.compile(
    r"(?i)[\"']?(?:api[_-]?key|token|password|secret|credential|authorization)[\"']?\s*[:=]"
)
_SENSITIVE_BEARER = re.compile(r"(?i)\bBearer\s+\S+")
_SENSITIVE_PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")


def _contains_sensitive_text(value: str) -> bool:
    return any(
        pattern.search(value)
        for pattern in (_SENSITIVE_TEXT, _SENSITIVE_BEARER, _SENSITIVE_PRIVATE_KEY)
    )


def validate_memory_entry(key: str, value: str) -> None:
    """Reject sensitive entries instead of storing a seemingly safe copy."""

    if not isinstance(key, str) or not key or not isinstance(value, str) or not value:
        raise ValueError("memory key and value must be non-empty strings")
    if _SENSITIVE_KEY.search(key) or _contains_sensitive_text(key):
        raise ValueError("memory secret keys are not allowed")
    if _contains_sensitive_text(value):
        raise ValueError("memory secret values are not allowed")


class LocalMemory:
    """Save, search, and forget non-secret entries for allowed splits."""

    def __init__(
        self,
        allowed_splits: set[str] | frozenset[str] | list[str],
        path: Path | None = None,
    ) -> None:
        splits = frozenset(allowed_splits)
        if not splits or any(
            not isinstance(split, str) or not split for split in splits
        ):
            raise ValueError("memory allowed_splits must contain non-empty strings")
        if "test" in splits:
            raise ValueError("test split must never enter optimizer memory")
        self._allowed_splits = splits
        self._path = Path(path) if path is not None else None
        self._lock = threading.RLock()
        self._entries: dict[str, dict[str, str]] = {}
        self._load()

    def _validate_split(self, split: str) -> None:
        if (
            not isinstance(split, str)
            or split not in self._allowed_splits
            or split == "test"
        ):
            raise ValueError(f"memory split is not allowed: {split}")

    @staticmethod
    def _validate_entry(key: str, value: str) -> None:
        validate_memory_entry(key, value)

    def _load(self) -> None:
        if self._path is None or not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError("memory store is invalid") from exc
        if not isinstance(raw, dict):
            raise ValueError("memory store must contain an object")  # noqa: TRY004
        for key, entry in raw.items():
            if not isinstance(entry, dict) or set(entry) != {"value", "split"}:
                raise ValueError("memory store entry is invalid")
            value = entry.get("value")
            split = entry.get("split")
            if not isinstance(value, str) or not isinstance(split, str):
                raise ValueError("memory store entry is invalid")  # noqa: TRY004
            self._validate_split(split)
            self._validate_entry(key, value)
            self._entries[key] = {"value": value, "split": split}

    def _write(self) -> None:
        if self._path is None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            key: {"value": entry["value"], "split": entry["split"]}
            for key, entry in sorted(self._entries.items())
        }
        temporary_name = ""
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self._path.parent,
                prefix=f".{self._path.name}.",
                delete=False,
            ) as temporary:
                temporary_name = temporary.name
                json.dump(payload, temporary, ensure_ascii=False, sort_keys=True)
            os.replace(temporary_name, self._path)
        finally:
            if temporary_name and os.path.exists(temporary_name):
                os.unlink(temporary_name)

    def save(self, key: str, value: str, split: str) -> None:
        self._validate_split(split)
        self._validate_entry(key, value)
        with self._lock:
            self._entries[key] = {"value": value, "split": split}
            self._write()

    def search(self, query: str, split: str) -> list[dict[str, str]]:
        if not isinstance(query, str):
            raise ValueError("memory search query must be a string")  # noqa: TRY004
        self._validate_split(split)
        with self._lock:
            return [
                {"key": key, "value": entry["value"], "split": entry["split"]}
                for key, entry in sorted(self._entries.items())
                if entry["split"] == split and query in key
            ]

    def forget(self, key: str, split: str) -> bool:
        if not isinstance(key, str) or not key:
            raise ValueError("memory key must be a non-empty string")
        self._validate_split(split)
        with self._lock:
            entry = self._entries.get(key)
            if entry is None or entry["split"] != split:
                return False
            del self._entries[key]
            self._write()
            return True
