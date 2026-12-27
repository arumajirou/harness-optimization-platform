import importlib

import pytest

from optimizer_platform.infrastructure.artifacts.local import LocalArtifactStore
from optimizer_platform.modules.experiments.domain import Budget


def test_known_billing_is_settled_only_with_an_artifact_reference(tmp_path):
    billing = importlib.import_module("optimizer_platform.contracts.billing")
    reconciliation_module = importlib.import_module(
        "optimizer_platform.modules.experiments.reconciliation"
    )
    ports = importlib.import_module("optimizer_platform.contracts.ports")
    budget = Budget(limit_micro_usd=1_000)
    reservation = budget.reserve("experiment-1", 500)
    artifacts = LocalArtifactStore(tmp_path / "artifacts")
    evidence = artifacts.put(b"invoice")
    reconciliation = reconciliation_module.BudgetBillingReconciliation(budget, artifacts)

    assert isinstance(reconciliation, ports.BillingReconciliation)
    reconciliation.reconcile(
        billing.BillingReport(
            reservation_id=reservation,
            actual_micro_usd=400,
            evidence_ref=evidence,
        )
    )

    snapshot = budget.snapshot("experiment-1")
    assert snapshot["settled_total"] == 400
    assert snapshot["open_total"] == 0


def test_unknown_billing_keeps_the_reservation_open(tmp_path):
    billing = importlib.import_module("optimizer_platform.contracts.billing")
    reconciliation_module = importlib.import_module(
        "optimizer_platform.modules.experiments.reconciliation"
    )
    budget = Budget(limit_micro_usd=1_000)
    reservation = budget.reserve("experiment-1", 500)
    reconciliation = reconciliation_module.BudgetBillingReconciliation(
        budget, LocalArtifactStore(tmp_path / "artifacts")
    )

    reconciliation.reconcile(
        billing.BillingReport(
            reservation_id=reservation,
            actual_micro_usd=None,
            reason="provider_timeout",
        )
    )

    snapshot = budget.snapshot("experiment-1")
    assert snapshot["settled_total"] == 0
    assert snapshot["open_total"] == 500
    assert snapshot["unknown_reservations"] == [reservation]


def test_known_billing_requires_evidence_before_settlement(tmp_path):
    billing = importlib.import_module("optimizer_platform.contracts.billing")

    with pytest.raises(ValueError, match="evidence"):
        billing.BillingReport(
            reservation_id="reservation-1",
            actual_micro_usd=400,
        )
