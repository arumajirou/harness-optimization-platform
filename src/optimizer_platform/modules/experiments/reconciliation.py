"""Reconcile external billing reports through the existing budget port."""

from __future__ import annotations

from optimizer_platform.contracts.billing import BillingReport
from optimizer_platform.contracts.ports import ArtifactStore, BudgetAccounting


class BudgetBillingReconciliation:
    def __init__(self, budget: BudgetAccounting, artifacts: ArtifactStore) -> None:
        self._budget = budget
        self._artifacts = artifacts

    def reconcile(self, report: BillingReport) -> None:
        if report.actual_micro_usd is None:
            self._budget.hold_unknown(report.reservation_id, report.reason)
            return
        assert report.evidence_ref is not None
        self._artifacts.get(report.evidence_ref)
        self._budget.settle(report.reservation_id, report.actual_micro_usd)
