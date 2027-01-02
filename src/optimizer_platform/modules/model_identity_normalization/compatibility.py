"""Compatibility validation (Phase 8 Step A).

Never merges different weights (Tier 1 difference -> REJECT).
Never guesses unknown compatibility (runtime param difference -> ESCALATE).
Ctx sufficiency adoption follows SESSION_MODEL_POLICY P4 (Tier 2 must match).
"""
from __future__ import annotations

from dataclasses import dataclass

from .identities import RuntimeConfigIdentity


@dataclass(frozen=True)
class CompatibilityDecision:
    action: str  # ADOPT_RESIDENT | ESCALATE | REJECT
    reason: str


def validate_compatibility(
    requested: RuntimeConfigIdentity, resident: RuntimeConfigIdentity
) -> CompatibilityDecision:
    if requested.logical.weight.identity_key() != resident.logical.weight.identity_key():
        return CompatibilityDecision("REJECT", "WEIGHTS_DIFFER: tier1 mismatch, merge forbidden")
    if requested.logical.identity_key() != resident.logical.identity_key():
        return CompatibilityDecision("REJECT", "ADAPTER_DIFFER: logical model mismatch")
    if (
        requested.kv_format != resident.kv_format
        or requested.engine_release != resident.engine_release
        or sorted(requested.launch_params) != sorted(resident.launch_params)
    ):
        return CompatibilityDecision(
            "ESCALATE", "RUNTIME_PARAM_DIFFER: unknown compatibility, not guessed"
        )
    if resident.max_context >= requested.max_context:
        return CompatibilityDecision("ADOPT_RESIDENT", "CTX_SUFFICIENT")
    return CompatibilityDecision(
        "ESCALATE", "CONTEXT_INSUFFICIENT: resident ctx < requested ctx"
    )