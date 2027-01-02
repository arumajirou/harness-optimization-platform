from __future__ import annotations

from optimizer_platform.contracts.execution import (
    NOT_APPLICABLE,
    CostBreakdown,
    ExecutionResult,
)
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore


def test_sqlite_preserves_zero_na_and_unknown_cost_semantics(tmp_path) -> None:
    store = SqliteStore(tmp_path / "roundtrip.sqlite")
    cost = CostBreakdown(
        target_agent=0,
        candidate_generation=NOT_APPLICABLE,
        reflection=None,
        judge=0,
        retries=NOT_APPLICABLE,
        local_compute=123,
    )
    result = ExecutionResult(
        config_hash="c" * 64,
        idempotency_key="key-1",
        cost_breakdown=cost,
        config={"model_ref": "m"},
    )
    store.save_execution("e", result)

    restored = store.get_execution("key-1")
    assert restored is not None

    assert restored.cost_breakdown.target_agent == 0
    assert restored.cost_breakdown.candidate_generation == NOT_APPLICABLE
    assert restored.cost_breakdown.reflection is None
    assert restored.cost_breakdown.judge == 0
    assert restored.cost_breakdown.local_compute == 123
    assert restored.cost_micro_usd is None
    assert restored.config == {"model_ref": "m"}
    store.close()
