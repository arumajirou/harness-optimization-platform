"""Canonical model identity: MODEL_ID_NORMALIZATION.md §3 (identity tuple).

canonical_id depends ONLY on the serving identity tuple (weights, adapter set,
max_context, kv, quant, engine_release). Model names are never part of the
identity: two differently-named entries with the same tuple share one id, and
the same name with a different tuple is a different id.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class AdapterSpec:
    """One LoRA/adapter contribution: file path + blend scale."""

    file: str
    scale: float


@dataclass(frozen=True)
class IdentityTuple:
    """Serving identity. Name-free by construction."""

    weights: str
    max_context: int
    kv: str
    quant: str
    engine_release: str
    adapters: tuple[AdapterSpec, ...] = ()

    def canonical_dict(self) -> dict[str, Any]:
        return {
            "weights": self.weights,
            "max_context": self.max_context,
            "kv": self.kv,
            "quant": self.quant,
            "engine_release": self.engine_release,
            "adapters": [
                {"file": f, "scale": s} for f, s in normalize_adapters(self.adapters)
            ],
        }


def normalize_adapters(adapters: Any) -> tuple[tuple[str, float], ...]:
    """Order-independent adapter key: sorted (file, scale) pairs."""
    return tuple(sorted((a.file, a.scale) for a in adapters))


def canonical_id(t: IdentityTuple) -> str:
    """SHA256 over the canonical JSON of the identity tuple (PR#69 C1 pattern)."""
    payload = json.dumps(t.canonical_dict(), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()