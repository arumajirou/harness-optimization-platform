"""Runtime model registry: models and adapters with SHA256 provenance.

Domain module: stdlib only, no SDK/DB/systemd dependencies (DIRECTORY_STRUCTURE
dependency rules). Records immutable entries; lifecycle operations consult
``verify``/``adapter_conflicts`` before acting (runtime hardening Task 1).

J-06: every entry carries its effective configuration (base model,
quantization, context, KV, adapter hashes+scale, speculative decoding, engine
arguments) and a deterministic ``effective_fingerprint``. Alias registration
and resolution consult the fingerprint: an alias whose effective configuration
differs from its canonical model is rejected (fail-closed), and the registry
feeds the ResidencyController's alias/fingerprint path.
"""

from __future__ import annotations

import builtins
import hashlib
import json
from dataclasses import dataclass


class RegistryError(ValueError):
    pass


@dataclass(frozen=True)
class AdapterEntry:
    name: str
    sha256: str
    scale: float = 1.0


@dataclass(frozen=True)
class ModelEntry:
    name: str
    sha256: str
    vram_mib: int
    startup_timeout_seconds: float
    adapters: tuple[AdapterEntry, ...] = ()
    # J-06 effective-configuration fields (defaults keep legacy entries valid)
    quantization: str = ""
    context_tokens: int | None = None
    kv_cache: str = ""
    speculative_decoding: str = ""
    engine_args: tuple[str, ...] = ()

    def effective_fingerprint(self) -> str:
        """Deterministic SHA256 over the effective serving configuration.

        The model *name* is identity, not configuration: an alias carries a
        different name but must carry an identical fingerprint. Resource
        estimates (vram/timeout) are not serving configuration.
        """
        payload = {
            "base_sha256": self.sha256,
            "quantization": self.quantization,
            "context_tokens": self.context_tokens,
            "kv_cache": self.kv_cache,
            "adapters": [
                {"name": a.name, "sha256": a.sha256, "scale": a.scale} for a in self.adapters
            ],
            "speculative_decoding": self.speculative_decoding,
            "engine_args": list(self.engine_args),
        }
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _validate(entry: ModelEntry) -> None:
    if not entry.name:
        raise RegistryError("model name must be non-empty")
    if not entry.sha256:
        raise RegistryError(f"model {entry.name}: sha256 must be non-empty")
    if entry.vram_mib <= 0:
        raise RegistryError(f"model {entry.name}: vram_mib must be positive")
    if entry.startup_timeout_seconds <= 0:
        raise RegistryError(f"model {entry.name}: startup_timeout_seconds must be positive")
    if entry.context_tokens is not None and entry.context_tokens <= 0:
        raise RegistryError(f"model {entry.name}: context_tokens must be positive")
    for adapter in entry.adapters:
        if not adapter.name or not adapter.sha256:
            raise RegistryError(f"model {entry.name}: adapter entries require name and sha256")
        if adapter.scale <= 0:
            raise RegistryError(f"model {entry.name}: adapter {adapter.name} scale must be positive")
    for arg in entry.engine_args:
        if not arg:
            raise RegistryError(f"model {entry.name}: engine arguments must be non-empty")


class ModelRegistry:
    """Immutable registration of runtime models; insertion-ordered listing."""

    def __init__(self) -> None:
        self._entries: dict[str, ModelEntry] = {}
        self._alias_map: dict[str, str] = {}

    def register(self, entry: ModelEntry) -> None:
        _validate(entry)
        if entry.name in self._entries:
            raise RegistryError(f"model {entry.name} already registered")
        self._entries[entry.name] = entry

    def get(self, name: str) -> ModelEntry | None:
        return self._entries.get(name)

    def list(self) -> tuple[ModelEntry, ...]:
        return tuple(self._entries.values())

    def verify(self, name: str, observed_sha256: str) -> bool:
        entry = self._entries.get(name)
        return entry is not None and entry.sha256 == observed_sha256

    # -- J-06: fingerprint-bound alias registration and resolution --

    def fingerprint(self, name: str) -> str | None:
        entry = self._entries.get(name)
        return entry.effective_fingerprint() if entry is not None else None

    def register_alias(self, alias: str, canonical: str) -> None:
        """Declare that ``alias`` is served by ``canonical`` — rejected when any
        effective configuration differs (base model, quantization, context, KV,
        adapter hashes, adapter scale, speculative decoding, engine arguments).

        An alias without its own entry inherits the canonical configuration;
        an alias entry must carry an identical effective fingerprint."""
        if not alias or not canonical:
            raise RegistryError("alias and canonical names must be non-empty")
        if alias == canonical:
            raise RegistryError(f"alias {alias} cannot map to itself")
        if canonical not in self._entries:
            raise RegistryError(f"alias target {canonical} is not registered")
        existing = self._alias_map.get(alias)
        if existing is not None and existing != canonical:
            raise RegistryError(f"alias {alias} already maps to {existing}")
        entry = self._entries.get(alias)
        if entry is not None:
            canonical_fp = self._entries[canonical].effective_fingerprint()
            if entry.effective_fingerprint() != canonical_fp:
                raise RegistryError(
                    f"alias {alias} -> {canonical} rejected: effective configuration differs"
                )
        self._alias_map[alias] = canonical

    def resolve_alias(self, name: str) -> str:
        """Resolve alias chains (cycle-safe) to the canonical entry name."""
        seen: set[str] = set()
        while name in self._alias_map and name not in seen:
            seen.add(name)
            name = self._alias_map[name]
        return name

    def aliases_for(self, canonical: str) -> tuple[str, ...]:
        return tuple(alias for alias, target in self._alias_map.items() if target == canonical)

    def adapter_conflicts(self) -> builtins.list[tuple[str, str, str]]:
        """Same adapter name registered under different sha256 by two models."""
        by_adapter: dict[str, dict[str, str]] = {}
        for entry in self._entries.values():
            for adapter in entry.adapters:
                by_adapter.setdefault(adapter.name, {})[entry.name] = adapter.sha256
        conflicts: list[tuple[str, str, str]] = []
        for adapter_name, seen in sorted(by_adapter.items()):
            shas = sorted(set(seen.values()))
            if len(shas) > 1:
                models = sorted(seen)
                conflicts.append((models[0], models[1], adapter_name))
        return conflicts
