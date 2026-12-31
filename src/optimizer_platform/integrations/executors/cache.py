"""Read-only result cache for adaptive execution.

Caching applies only to successful, non-mutating runs.  Mutable Git state
is never cached without explicit invalidation (mission §4F): callers must
pass ``mutating=True`` for anything that can change the workspace, and
``invalidate`` drops entries by (backend, command) prefix.  TTL uses the
monotonic clock.
"""
from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

CacheKey = tuple[Any, ...]


@dataclass
class ResultCache:
    ttl_seconds: float = 300.0
    _entries: dict[CacheKey, tuple[float, Mapping[str, Any]]] = field(
        default_factory=dict
    )

    def get(self, key: CacheKey) -> Mapping[str, Any] | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        expires_at, value = entry
        if time.monotonic() >= expires_at:
            del self._entries[key]
            return None
        return value

    def put(
        self,
        key: CacheKey,
        outcome: Mapping[str, Any],
        *,
        mutating: bool = False,
    ) -> None:
        if mutating:
            return
        if outcome.get("returncode") != 0 or outcome.get("timed_out"):
            return
        self._entries[key] = (time.monotonic() + self.ttl_seconds, dict(outcome))

    def put_failure(self, key: CacheKey) -> None:
        """Explicit no-op: failures are never cached."""
        return

    def invalidate(self, prefix: CacheKey) -> None:
        width = len(prefix)
        for key in list(self._entries):
            if key[:width] == prefix:
                del self._entries[key]

    def __len__(self) -> int:
        return len(self._entries)