"""C1 — Unified Model Identity: 192K vs 512K-adapter models are distinct identities."""
from __future__ import annotations

import dataclasses
import hashlib
import json
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ModelIdentity:
    model_id: str
    model_sha256: str
    adapter_sha256: str | None
    adapter_composition: tuple[str, ...]
    quantization: str
    engine_version: str
    context_window: int
    kv_cache_format: str
    gpu_offload: str
    endpoint: str
    runtime_config_sha256: str

    def _canonical(self) -> dict[str, Any]:
        d = dataclasses.asdict(self)
        d["adapter_composition"] = list(d["adapter_composition"])
        return d

    def identity_key(self) -> str:
        blob = json.dumps(self._canonical(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(blob.encode()).hexdigest()


class IdentityMismatch(Exception):
    def __init__(self, fields: list[str]):
        self.fields = fields
        super().__init__(f"identity mismatch: {', '.join(fields)}")


def assert_identity_match(actual: ModelIdentity, expected: ModelIdentity) -> None:
    fields = [
        f.name
        for f in dataclasses.fields(ModelIdentity)
        if getattr(actual, f.name) != getattr(expected, f.name)
    ]
    if fields:
        raise IdentityMismatch(fields)