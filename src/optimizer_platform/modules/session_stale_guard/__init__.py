"""Session Stale Guard (Phase 11).

Structural prevention of implicit model switches within and across sessions:
pin-on-admission, explicit escalation as the only pin-mutating path, stale
generation rejection, tier1/2/3 identity validation, context-cap checks,
fallback/retry discipline and an append-only hash-chained audit log.

Pure domain logic: no SDK, DB, GPU or network dependencies. Backward
compatible — existing modules (model_identity_normalization,
client_config_drift) are untouched and merely consumed (ModelRef).
"""

from optimizer_platform.modules.session_stale_guard.guard import (
    GENESIS_HASH,
    AuditRecord,
    EscalationTicket,
    ModelIdentity,
    ModelRef,
    RetryControl,
    SessionGuard,
    StaleGenerationError,
    StaleGuardViolation,
)

__all__ = [
    "GENESIS_HASH",
    "AuditRecord",
    "EscalationTicket",
    "ModelIdentity",
    "ModelRef",
    "RetryControl",
    "SessionGuard",
    "StaleGenerationError",
    "StaleGuardViolation",
]
