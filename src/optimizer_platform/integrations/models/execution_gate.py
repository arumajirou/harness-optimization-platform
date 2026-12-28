"""Pre-execution permit gate for model calls (F10).

A valid plan is not authorization to execute a call: this gate only checks
that a planned call matches the operator's :class:`LiveCallPolicy` (expiry,
destination, budget) and preserves the default CLI restriction that
execution stays loopback-only.  External execution remains a separately
approved path (A15; gates G1/G2/G5) and is never granted here.  Pure
domain: no transport, no DB, no clock -- callers inject ``now``.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlparse

from optimizer_platform.integrations.models.live_call_policy import LiveCallPolicy

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


@dataclass(frozen=True)
class GateDecision:
    allowed: bool
    reason: str


def check_execution_permit(
    policy: LiveCallPolicy,
    *,
    plan_endpoint: str,
    plan_model_ref: str,
    estimated_cost_micro_usd: int | None = None,
    expires_at: float | None = None,
    now: float,
) -> GateDecision:
    """Refuse a planned call before any transport is touched.

    Order: policy validity, expiry, loopback class, destination match
    (contract-only permits must match endpoint host:port and model_ref
    exactly), then budget.  Any refusal happens before the caller may
    open a connection, so a refused plan produces zero communication.
    """
    try:
        state = policy.validate()
    except ValueError as exc:
        return GateDecision(False, f"policy_invalid: {exc}")
    if expires_at is not None and now >= expires_at:
        return GateDecision(False, "permit_expired")
    plan = urlparse(plan_endpoint)
    if plan.hostname not in _LOOPBACK_HOSTS:
        return GateDecision(False, "external_not_permitted")
    if state["state"] == "contract_only":
        target = urlparse(policy.endpoint or "")
        # Destination identity is host:port; the transport scheme is
        # enforced separately by the policy layer (HTTPS-only permits).
        if (target.hostname, target.port) != (plan.hostname, plan.port):
            return GateDecision(False, "destination_mismatch")
        if policy.model_ref != plan_model_ref:
            return GateDecision(False, "destination_mismatch")
    if (
        estimated_cost_micro_usd is not None
        and policy.budget_micro_usd is not None
        and estimated_cost_micro_usd > policy.budget_micro_usd
    ):
        return GateDecision(False, "budget_insufficient")
    reason = (
        "local_loopback_default"
        if state["state"] == "disabled"
        else "local_loopback_permit"
    )
    return GateDecision(True, reason)
