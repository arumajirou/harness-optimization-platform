"""Registry context: immutable candidates and generation-based deployment CAS."""

from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from optimizer_platform.contracts.candidate import (  # noqa: F401 - canonical_hash is re-exported as part of the registry surface (sqlite_store/tests import it from here)
    CandidateVersion,
    canonical_hash,
)


class PromotionConflict(Exception):
    """Raised when promoting or rolling back against a stale generation."""


class CandidateModified(Exception):
    """Raised when the candidate hash changed after evaluation."""


class HarnessVersion(CandidateVersion):
    """Compatibility factory for the original harness configuration API.

    It is a CandidateVersion, not a second identity system: its hash covers the
    same complete configuration and its nested config is immutable.
    """

    def __init__(
        self,
        model_ref: str,
        prompt_ref: str,
        reasoning_policy: Mapping[str, Any] | None = None,
        retry_policy: Mapping[str, Any] | None = None,
        context_policy: Mapping[str, Any] | None = None,
        tool_allowlist: tuple[str, ...] = (),
        verification_policy: Mapping[str, Any] | None = None,
    ) -> None:
        config = {
            "model_ref": model_ref,
            "prompt_ref": prompt_ref,
            "reasoning_policy": dict(reasoning_policy or {}),
            "retry_policy": dict(retry_policy or {}),
            "context_policy": dict(context_policy or {}),
            "tool_allowlist": list(tool_allowlist),
            "verification_policy": dict(verification_policy or {}),
        }
        super().__init__(config=config, optimizer_source="baseline")

    @property
    def model_ref(self) -> str:
        return self.config["model_ref"]

    @property
    def prompt_ref(self) -> str:
        return self.config["prompt_ref"]


@dataclass
class Deployment:
    """Active/previous references with an atomic generation counter."""

    active_hash: str | None = None
    previous_hash: str | None = None
    generation: int = 0

    def promote(
        self, candidate_hash: str, evaluated_hash: str, expected_generation: int
    ) -> None:
        if not candidate_hash or candidate_hash != evaluated_hash:
            raise CandidateModified("candidate hash differs from evaluated hash")
        if expected_generation != self.generation:
            raise PromotionConflict(
                f"expected generation {expected_generation}, found {self.generation}"
            )
        self.previous_hash = self.active_hash
        self.active_hash = candidate_hash
        self.generation += 1

    def rollback(self, expected_generation: int | None = None) -> str | None:
        """Restore the previous healthy version and optionally CAS the generation."""

        if expected_generation is not None and expected_generation != self.generation:
            raise PromotionConflict(
                f"expected generation {expected_generation}, found {self.generation}"
            )
        if self.previous_hash is None:
            raise ValueError("no previous version to roll back to")
        self.active_hash, self.previous_hash = self.previous_hash, None
        self.generation += 1
        return self.active_hash


class InMemoryCandidateRegistry:
    """Small registry implementation useful for deterministic application tests."""

    def __init__(self) -> None:
        self._versions: dict[str, CandidateVersion] = {}
        self._deployment = Deployment()
        self._lock = threading.RLock()

    def register(self, version: CandidateVersion) -> str:
        with self._lock:
            assert version.content_hash is not None
            self._versions.setdefault(version.content_hash, version)
            return version.content_hash

    def get(self, content_hash: str) -> CandidateVersion | None:
        with self._lock:
            return self._versions.get(content_hash)

    def active(self) -> str | None:
        with self._lock:
            return self._deployment.active_hash

    def deployment(self) -> Deployment:
        with self._lock:
            return Deployment(
                active_hash=self._deployment.active_hash,
                previous_hash=self._deployment.previous_hash,
                generation=self._deployment.generation,
            )

    def promote(
        self, candidate_hash: str, evaluated_hash: str, expected_generation: int
    ) -> Deployment:
        with self._lock:
            if self.get(candidate_hash) is None:
                raise KeyError(f"unknown candidate {candidate_hash}")
            self._deployment.promote(
                candidate_hash, evaluated_hash, expected_generation
            )
            return self.deployment()

    def rollback(self, expected_generation: int | None = None) -> Deployment:
        with self._lock:
            self._deployment.rollback(expected_generation)
            return self.deployment()
