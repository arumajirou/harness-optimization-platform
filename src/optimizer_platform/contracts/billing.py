"""External billing reconciliation reports."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BillingReport:
    reservation_id: str
    actual_micro_usd: int | None
    evidence_ref: str | None = None
    reason: str = "unknown_billing"

    def __post_init__(self) -> None:
        if not isinstance(self.reservation_id, str) or not self.reservation_id:
            raise ValueError("reservation_id must be a non-empty string")
        if self.actual_micro_usd is not None and (
            isinstance(self.actual_micro_usd, bool)
            or not isinstance(self.actual_micro_usd, int)
            or self.actual_micro_usd < 0
        ):
            raise ValueError("actual cost must be a non-negative integer or unknown")
        if self.evidence_ref is not None and (
            not isinstance(self.evidence_ref, str) or not self.evidence_ref
        ):
            raise ValueError("evidence_ref must be a non-empty string when supplied")
        if self.actual_micro_usd is not None and self.evidence_ref is None:
            raise ValueError("known billing requires an evidence_ref")
        if not isinstance(self.reason, str) or not self.reason:
            raise ValueError("reason must be a non-empty string")
