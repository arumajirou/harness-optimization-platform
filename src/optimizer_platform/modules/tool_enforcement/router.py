"""UATEP v1.2 T-V12-02: deterministic Command Router (stdlib only).

Policy-versioned category routing: preferred tools first, denied tools are
never selectable, bounded fallback list, and an auditable decision record.
Correctness over speed: no candidate is chosen without a successful probe.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .registry import ToolProber


class RouterError(ValueError):
    """Routing failure: unknown category or no available tool."""


@dataclass(frozen=True)
class CategoryPolicy:
    preferred: tuple[str, ...] = ()
    fallback: tuple[str, ...] = ()
    denied: frozenset[str] = frozenset()

    @classmethod
    def from_mapping(cls, spec: dict) -> "CategoryPolicy":
        for field_name in ("preferred", "fallback", "denied"):
            value = spec.get(field_name, ())
            if not isinstance(value, (list, tuple)):
                raise ValueError(f"category field {field_name!r} must be a list")
        return cls(
            preferred=tuple(spec.get("preferred", ())),
            fallback=tuple(spec.get("fallback", ())),
            denied=frozenset(spec.get("denied", ())),
        )


@dataclass(frozen=True)
class RouterPolicy:
    version: str
    categories: dict[str, CategoryPolicy] = field(default_factory=dict)

    def __post_init__(self) -> None:
        normalized = {
            name: (
                spec
                if isinstance(spec, CategoryPolicy)
                else CategoryPolicy.from_mapping(spec)
            )
            for name, spec in self.categories.items()
        }
        object.__setattr__(self, "categories", normalized)

    @classmethod
    def from_mapping(cls, version: str, raw: dict[str, dict]) -> "RouterPolicy":
        return cls(version=version, categories=raw)


@dataclass(frozen=True)
class RouteDecision:
    category: str
    chosen: str
    policy_version: str
    probed: tuple[str, ...]
    used_fallback: bool
    chosen_path: str = ""


class CommandRouter:
    def __init__(self, policy: RouterPolicy, prober: ToolProber) -> None:
        self._policy = policy
        self._prober = prober

    def route(self, category: str) -> RouteDecision:
        spec = self._policy.categories.get(category)
        if spec is None:
            raise RouterError(f"unknown category: {category}")
        probed: list[str] = []

        def first_available(names: tuple[str, ...]) -> tuple[str, str] | None:
            for name in names:
                if name in spec.denied or name in probed:
                    continue
                probed.append(name)
                result = self._prober.probe(name)
                if result.found:
                    return name, result.path or ""
            return None

        hit = first_available(spec.preferred)
        used_fallback = False
        if hit is None:
            hit = first_available(spec.fallback)
            used_fallback = hit is not None
        if hit is None:
            raise RouterError(f"no available tool for category: {category}")
        chosen, chosen_path = hit
        return RouteDecision(
            category=category,
            chosen=chosen,
            policy_version=self._policy.version,
            probed=tuple(probed),
            used_fallback=used_fallback,
            chosen_path=chosen_path,
        )