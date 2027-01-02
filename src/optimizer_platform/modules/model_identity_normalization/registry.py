"""Alias mapping registry (Phase 8 Step A).

Rules (MODEL_IDENTITY_THREE_LAYER.md R-1/R-4/R-5):
- aliases are allowed only within the same Tier 1 (cross-tier1 rejected);
- existing aliases/models are never deleted or overwritten (collision errors);
- in-use model ids are never mutated: the registry only adds mappings.
"""
from __future__ import annotations

from .identities import RuntimeConfigIdentity, WeightIdentity


class UnknownModelIdError(ValueError):
    """A model/alias id is not registered."""


class AliasCollisionError(ValueError):
    """An alias or model id already exists (never overwritten/deleted)."""


class CrossTier1AliasError(ValueError):
    """An alias would resolve across different physical weights (forbidden)."""


class ModelIdentityRegistry:
    def __init__(self) -> None:
        self._models: dict[str, RuntimeConfigIdentity] = {}
        self._aliases: dict[str, str] = {}

    def register_model(self, model_id: str, runtime: RuntimeConfigIdentity) -> None:
        if model_id in self._models or model_id in self._aliases:
            raise AliasCollisionError(f"model id already registered: {model_id}")
        self._models[model_id] = runtime

    def register_alias(
        self,
        alias: str,
        target_model_id: str,
        alias_weight: WeightIdentity,
    ) -> None:
        if target_model_id not in self._models:
            raise UnknownModelIdError(f"alias target not registered: {target_model_id}")
        if alias in self._models or alias in self._aliases:
            raise AliasCollisionError(f"alias already exists: {alias}")
        target_tier1 = self._models[target_model_id].logical.weight.identity_key()
        if alias_weight.identity_key() != target_tier1:
            raise CrossTier1AliasError(
                f"alias {alias} crosses Tier 1 boundaries (weights differ)"
            )
        self._aliases[alias] = target_model_id

    def resolve(self, model_id: str) -> RuntimeConfigIdentity:
        target = self._aliases.get(model_id, model_id)
        if target not in self._models:
            raise UnknownModelIdError(f"unknown model id: {model_id}")
        return self._models[target]

    def aliases_of(self, model_id: str) -> tuple[str, ...]:
        return tuple(sorted(a for a, t in self._aliases.items() if t == model_id))

    def registered_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._models))

    def tier1_partition(self) -> dict[str, tuple[str, ...]]:
        """Partition registered model ids by Tier 1 (physical weights) key."""
        partition: dict[str, list[str]] = {}
        for model_id, runtime in self._models.items():
            partition.setdefault(
                runtime.logical.weight.identity_key(), []
            ).append(model_id)
        return {k: tuple(sorted(v)) for k, v in partition.items()}