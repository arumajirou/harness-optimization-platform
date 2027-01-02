"""Canonical registry: MODEL_ID_NORMALIZATION.md R1/R4 (alias resolution).

Legacy model IDs resolve to one canonical entry. Collisions (same canonical id
on different entries, or one alias claimed by different canonical ids) are
detected fail-closed; duplicate registration of the same entry is a no-op.
"""

from __future__ import annotations


class AliasCollisionError(Exception):
    """Raised when an alias or canonical id is claimed by more than one entry."""


class CanonicalRegistry:
    def __init__(self) -> None:
        self._entry_by_canonical: dict[str, str] = {}
        self._canonical_by_alias: dict[str, str] = {}

    def add(self, *, canonical_id: str, entry_id: str, aliases: tuple[str, ...]) -> None:
        existing = self._entry_by_canonical.get(canonical_id)
        if existing is not None and existing != entry_id:
            raise AliasCollisionError(
                f"canonical_id {canonical_id!r} already bound to entry {existing!r}"
            )
        for alias in aliases:
            holder = self._canonical_by_alias.get(alias)
            if holder is not None and holder != canonical_id:
                raise AliasCollisionError(
                    f"alias {alias!r} already resolves to canonical {holder!r}"
                )
        # validate first, then commit (no partial state on rejection)
        self._entry_by_canonical[canonical_id] = entry_id
        for alias in aliases:
            self._canonical_by_alias[alias] = canonical_id

    def resolve(self, alias: str) -> str:
        if alias not in self._canonical_by_alias:
            raise KeyError(f"unknown model alias {alias!r}")
        return self._canonical_by_alias[alias]