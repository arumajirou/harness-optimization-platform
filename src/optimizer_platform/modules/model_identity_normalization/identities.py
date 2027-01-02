"""Three-tier identity primitives (Tier 1/2/3) with canonical SHA256 keys."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass


def _canonical(payload: dict) -> str:
    return json.dumps(payload, sort_keys=True)


def _sha256(payload: dict) -> str:
    return hashlib.sha256(_canonical(payload).encode()).hexdigest()


@dataclass(frozen=True)
class WeightIdentity:
    """Tier 1 — Physical Model / Weight Identity (one weights artifact)."""

    weights_path: str
    weights_size: int
    weights_inode: str
    quantization: str

    def identity_key(self) -> str:
        return _sha256(
            {
                "tier": 1,
                "weights_path": self.weights_path,
                "weights_size": self.weights_size,
                "weights_inode": self.weights_inode,
                "quantization": self.quantization,
            }
        )


@dataclass(frozen=True)
class LogicalModelIdentity:
    """Tier 2 — Logical Model Identity (Tier 1 + adapter set)."""

    weight: WeightIdentity
    adapters: tuple[tuple[str, float], ...] = ()

    def identity_key(self) -> str:
        return _sha256(
            {
                "tier": 2,
                "tier1": self.weight.identity_key(),
                "adapters": sorted(self.adapters),
            }
        )


@dataclass(frozen=True)
class RuntimeConfigIdentity:
    """Tier 3 — Runtime Configuration Identity (Tier 2 + serving params)."""

    logical: LogicalModelIdentity
    max_context: int
    kv_format: str
    engine_release: str
    launch_params: tuple[tuple[str, str], ...] = ()

    def identity_key(self) -> str:
        return _sha256(
            {
                "tier": 3,
                "tier2": self.logical.identity_key(),
                "max_context": self.max_context,
                "kv_format": self.kv_format,
                "engine_release": self.engine_release,
                "launch_params": sorted(self.launch_params),
            }
        )