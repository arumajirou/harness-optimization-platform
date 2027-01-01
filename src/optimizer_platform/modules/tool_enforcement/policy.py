"""UATEP v1.2 Step 4: fail-closed runtime policy gate (stdlib only)."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Policy:
    version: str
    allow: frozenset[str] = field(default_factory=frozenset)
    deny: frozenset[str] = field(default_factory=frozenset)
    pins: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class AuthDecision:
    allowed: bool
    reason: str
    policy_version: str


class PolicyGate:
    """Fail-closed authorization: deny beats allow; unknown tools are denied;
    version pins are enforced when observed_version is supplied (or required)."""

    def __init__(self, policy: Policy) -> None:
        self._policy = policy

    @property
    def policy(self) -> Policy:
        return self._policy

    def authorize(
        self,
        name: str,
        argv: list[str],
        *,
        observed_version: str | None = None,
    ) -> AuthDecision:
        p = self._policy
        if name in p.deny:
            return AuthDecision(False, "denied_by_policy", p.version)
        if name not in p.allow:
            return AuthDecision(False, "not_in_allowlist", p.version)
        pin = p.pins.get(name)
        if pin is not None:
            if observed_version is None:
                return AuthDecision(False, "version_unverified", p.version)
            if pin not in observed_version:
                return AuthDecision(False, "version_pin_mismatch", p.version)
        return AuthDecision(True, "authorized", p.version)