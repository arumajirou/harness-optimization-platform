import threading

import pytest

from optimizer_platform.modules.experiments.domain import (
    Budget,
    Trial,
    TrialError,
    TrialStatus,
)
from optimizer_platform.modules.registry.domain import (
    CandidateModified,
    Deployment,
    HarnessVersion,
    PromotionConflict,
    canonical_hash,
)


# TDD 1: stable hash regardless of input ordering
def test_harness_hash_is_stable():
    a = {"model_ref": "m", "prompt_ref": "p", "reasoning_policy": {"x": 1, "y": 2}}
    b = {"prompt_ref": "p", "model_ref": "m", "reasoning_policy": {"y": 2, "x": 1}}
    assert canonical_hash(a) == canonical_hash(b)
    v1 = HarnessVersion(
        model_ref="m", prompt_ref="p", reasoning_policy={"x": 1, "y": 2}
    )
    v2 = HarnessVersion(
        model_ref="m", prompt_ref="p", reasoning_policy={"y": 2, "x": 1}
    )
    assert v1.content_hash == v2.content_hash


# TDD 2: invalid budgets rejected
def test_invalid_budget_rejected():
    with pytest.raises(Exception):  # noqa: B017
        Budget(limit_micro_usd=-1)
    with pytest.raises(Exception):  # noqa: B017
        Budget(limit_micro_usd=100, currency="JPY")
    b = Budget(limit_micro_usd=100)
    with pytest.raises(Exception):  # noqa: B017
        b.reserve(101)
    with pytest.raises(Exception):  # noqa: B017
        b.reserve(0)


# TDD 3: trial finalizes once
def test_trial_finishes_once():
    t = Trial("t1", "e1", "h", "r1", 1, "k1")
    t.finalize(TrialStatus.SUCCEEDED, 10)
    with pytest.raises(TrialError):
        t.finalize(TrialStatus.FAILED, 20)


# TDD 10: atomic budget reservations under concurrency
def test_budget_reservations_are_atomic():
    b = Budget(limit_micro_usd=1_000)
    errors = []

    def worker():
        try:
            b.reserve(600)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert b.reserved_total <= b.limit_micro_usd
    assert len(errors) == 3


# TDD 11: timeout preserves reservation (unknown cost not released)
def test_timeout_preserves_reservation():
    b = Budget(limit_micro_usd=1_000)
    rid = b.reserve(500)
    b.hold_unknown(rid)
    assert b.reserved_total == 500
    assert b.settled_total == 0


# TDD 7: promotion uses evaluated hash
def test_promote_uses_evaluated_hash():
    d = Deployment()
    with pytest.raises(CandidateModified):
        d.promote(
            "h_new", "h_evaluated", expected_generation=0
        )  # candidate changed after evaluation


# TDD 8: concurrent promotion conflicts
def test_concurrent_promotion_conflicts():
    d = Deployment()
    d.promote("h1", "h1", expected_generation=0)
    with pytest.raises(PromotionConflict):
        d.promote("h2", "h2", expected_generation=0)


# TDD 9: rollback restores previous
def test_rollback_restores_previous():
    d = Deployment()
    d.promote("h1", "h1", expected_generation=0)
    d.promote("h2", "h2", expected_generation=1)
    assert d.rollback() == "h1"
    assert d.active_hash == "h1"
