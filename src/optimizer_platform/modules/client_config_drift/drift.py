"""Drift remediation primitives (Phase 9 §6 CPU test matrix D1-D14).

Invariants:
- a pinned session's model never changes implicitly (PinViolation);
- unknown compatibility is never guessed (escalate/reject);
- fallback fires only on explicit failure events; retry never mutates model;
- rollback discards candidates only; production files stay untouched.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import NamedTuple


class ModelRef(NamedTuple):
    provider: str
    model_id: str
    variant: str | None


def parse_ref(spec: str) -> ModelRef:
    """Parse 'provider/model_id' or 'provider/model_id#variant'."""
    provider, _, rest = spec.partition("/")
    model_id, _, variant = rest.partition("#")
    return ModelRef(provider, model_id, variant or None)


def resolve_default(config: dict) -> ModelRef:
    return parse_ref(config["model"])


def resolve_agent_model(config: dict, agent: str) -> ModelRef | None:
    cfg = (config.get("agent") or {}).get(agent) or {}
    model = cfg.get("model")
    return parse_ref(model) if model else None


def resolve_effective(config: dict, agent: str) -> ModelRef:
    """Agent model wins over default; absent agent model inherits default."""
    return resolve_agent_model(config, agent) or resolve_default(config)


def subagent_model(agent_ref: ModelRef) -> ModelRef:
    """Upstream has no per-subagent model config; subagent inherits agent ref."""
    return agent_ref


class PinViolation(RuntimeError):
    """A pinned session was asked to switch model implicitly."""


class SessionPolicy:
    """Pin-on-admission session model policy (SESSION_POLICY_V2 §2)."""

    def __init__(self) -> None:
        self._pins: dict[str, ModelRef] = {}

    def pin(self, session_id: str, ref: ModelRef) -> ModelRef:
        existing = self._pins.get(session_id)
        if existing is not None and existing != ref:
            raise PinViolation(
                f"session {session_id} pinned to {existing}; implicit switch to {ref} refused"
            )
        self._pins.setdefault(session_id, ref)
        return self._pins[session_id]

    def restore(self, session_id: str, stored_ref: ModelRef) -> None:
        """Restore uses the stored ref; never re-resolves against config."""
        self._pins[session_id] = stored_ref

    def resolve(self, session_id: str) -> ModelRef:
        return self._pins[session_id]


@dataclass(frozen=True)
class RouteDecision:
    action: str  # ROUTE | SKIP


def thinking_route(
    requested: ModelRef, resident: ModelRef, stale_guard: bool
) -> RouteDecision:
    """P6 stale guard: skip background request when it differs from resident."""
    if stale_guard and requested != resident:
        return RouteDecision("SKIP")
    return RouteDecision("ROUTE")


def alias_consistency(model_id: str, routable: Sequence[str], aliases: dict) -> str:
    """ROUTABLE (primary id) | ALIAS (declared alias with routable target) | BROKEN."""
    routable_set = set(routable)
    if model_id in routable_set:
        return "ROUTABLE"
    target = aliases.get(model_id)
    if target is not None and target in routable_set:
        return "ALIAS"
    return "BROKEN"


def adapter_identity_equal(a: Sequence, b: Sequence) -> bool:
    """Tier-2 adapter sets are order-independent; difference means distinct identity."""
    return sorted(a) == sorted(b)


def ctx_compatible(requested: int, resident: int) -> bool:
    """Resident context must cover the requested context (P4)."""
    return resident >= requested


@dataclass(frozen=True)
class FallbackResult:
    triggered: bool
    target: str | None


class FallbackPolicy:
    def __init__(self, fallback: Sequence[str] = ()) -> None:
        self.fallback = tuple(fallback)

    def on_failure(self, explicit_event: bool) -> FallbackResult:
        """Fallback fires only on an explicit failure event, never implicitly."""
        if explicit_event and self.fallback:
            return FallbackResult(True, self.fallback[0])
        return FallbackResult(False, None)


class RetryPolicy:
    """Bounded retries; the model ref is stable across attempts."""

    def __init__(self, api_max_retries: int = 0, model_ref: ModelRef | None = None) -> None:
        self.max_attempts = 1 + max(0, api_max_retries)
        self._model_ref = model_ref

    def ref_for_attempt(self, attempt: int) -> ModelRef | None:
        return self._model_ref


class UnknownModelError(ValueError):
    """A requested model id is neither primary-routable nor a declared alias."""


def reject_unknown(model_id: str, routable: Sequence[str], aliases: dict) -> None:
    if alias_consistency(model_id, routable, aliases) == "BROKEN":
        raise UnknownModelError(f"model id not routable and not a declared alias: {model_id}")


@dataclass(frozen=True)
class RollbackResult:
    discarded: list
    production_untouched: bool


class RollbackPlan:
    """Candidates are phase artifacts; originals are verified by SHA256 only."""

    def __init__(self, candidates: Sequence[str], originals: dict) -> None:
        self.candidates = list(candidates)
        self.originals = dict(originals)

    def discard(self) -> RollbackResult:
        # By design no original file is modified; discard touches candidates only.
        return RollbackResult(discarded=list(self.candidates), production_untouched=True)

    def verify_original_sha(self, sha256: str) -> bool:
        return any(v == sha256 for v in self.originals.values())