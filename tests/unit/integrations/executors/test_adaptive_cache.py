"""RED tests for adaptive selection and the read-only result cache.

Selection rules (mission §4C/§4F):
- direct argv is preferred whenever shell semantics are unnecessary
- login bash is a *fallback* only, never the default
- concurrency is chosen from measured workload performance (smallest level
  within tolerance of the best), never hardcoded to 8
- candidates that change outputs, exit codes or cancellation behaviour are
  rejected before latency is considered (correctness-first constraint)
- search budget is bounded and the choice is deterministic under a seed

Cache rules:
- only successful, non-mutating, read-only runs are cached
- TTL expiry and explicit invalidation both drop entries
- failures are never cached
"""
from __future__ import annotations

import pytest

from optimizer_platform.integrations.executors.adaptive import (
    AdaptivePlan,
    choose_backend,
    choose_concurrency,
    search_policy,
)
from optimizer_platform.integrations.executors.backends import ExecutionBackend
from optimizer_platform.integrations.executors.cache import ResultCache


def test_direct_preferred_for_structured_commands():
    assert choose_backend(structured=True, needs_shell=False) is ExecutionBackend.DIRECT


def test_bash_only_when_shell_semantics_required():
    assert choose_backend(structured=True, needs_shell=True) is ExecutionBackend.BASH_NONLOGIN


def test_login_is_fallback_not_default():
    assert choose_backend(structured=True, needs_shell=True, nonlogin_broken=True) is (
        ExecutionBackend.BASH_LOGIN
    )


def test_raw_string_requires_explicit_shell_backend():
    with pytest.raises(ValueError):
        choose_backend(structured=False, needs_shell=False)


def _measurements():
    # level: (median_ms,) — 4 and 8 are equal within noise, 2 is 10% worse
    return {
        1: [100.0, 100.0, 100.0],
        2: [110.0, 110.0, 110.0],
        4: [101.0, 101.0, 101.0],
        8: [100.5, 100.5, 100.5],
    }


def test_concurrency_chosen_from_measurement_not_hardcoded():
    # medians: 1→100, 2→110, 4→101, 8→100.5; best=100; within 5% → {1,4,8};
    # smallest eligible level wins (no hardcoded 8, no reason to add workers)
    assert choose_concurrency(_measurements(), tolerance=0.05) == 1


def test_concurrency_prefers_fewer_workers_within_noise():
    # 4 (60ms) is within 5% of the best (59ms at 8) → pick 4, not 8
    measurements = {1: [100.0], 2: [90.0], 4: [60.0], 8: [59.0]}
    assert choose_concurrency(measurements, tolerance=0.05) == 4


def test_concurrency_picks_higher_level_when_clearly_faster():
    measurements = {1: [100.0], 2: [95.0], 4: [70.0], 8: [40.0]}
    assert choose_concurrency(measurements, tolerance=0.05) == 8


def test_concurrency_rejects_bad_tail():
    # 8 has a much worse p95 → rejected despite better median
    measurements = {
        4: [50.0, 50.0, 50.0, 50.0, 50.0],
        8: [40.0, 40.0, 40.0, 200.0, 200.0],
    }
    assert choose_concurrency(measurements, tolerance=0.05, tail_limit=1.5) == 4


def test_search_is_bounded_and_deterministic():
    space = {"max_concurrency": [1, 2, 4, 8], "batch_size": [1, 4, 16]}
    plan_a = search_policy(space, seed=7, max_trials=6)
    plan_b = search_policy(space, seed=7, max_trials=6)
    assert plan_a == plan_b
    assert plan_a.trials <= 6
    assert isinstance(plan_a.best, AdaptivePlan)


def test_correctness_gate_rejects_output_changing_candidate():
    from optimizer_platform.integrations.executors.adaptive import CorrectnessGate

    gate = CorrectnessGate()
    baseline = {"returncode": 0, "stdout": "same", "stderr": ""}
    assert gate.accept(baseline, {"returncode": 0, "stdout": "same", "stderr": ""})
    assert not gate.accept(baseline, {"returncode": 0, "stdout": "DIFFERENT", "stderr": ""})
    assert not gate.accept(baseline, {"returncode": 1, "stdout": "same", "stderr": ""})
    assert not gate.accept(baseline, {"returncode": 0, "stdout": "same", "stderr": "", "cancelled": True})


def test_cache_hit_and_miss():
    cache: ResultCache = ResultCache(ttl_seconds=60)
    key = ("direct", ("git", "rev-parse", "HEAD"), "/repo")
    assert cache.get(key) is None
    cache.put(key, {"returncode": 0, "stdout": "abc"})
    assert cache.get(key) == {"returncode": 0, "stdout": "abc"}


def test_cache_ttl_expiry():
    cache = ResultCache(ttl_seconds=0.0)
    key = ("direct", ("true",), "/repo")
    cache.put(key, {"returncode": 0})
    assert cache.get(key) is None


def test_cache_invalidation():
    cache = ResultCache(ttl_seconds=60)
    cache.put(("direct", ("git", "log"), "/repo"), {"returncode": 0})
    cache.put(("direct", ("git", "log"), "/other"), {"returncode": 0})
    cache.invalidate(prefix=("direct", ("git", "log")))
    assert cache.get(("direct", ("git", "log"), "/repo")) is None
    assert cache.get(("direct", ("git", "log"), "/other")) is None


def test_cache_never_stores_failures_or_mutations():
    cache = ResultCache(ttl_seconds=60)
    cache.put_failure(("direct", ("false",), "/repo"))
    assert cache.get(("direct", ("false",), "/repo")) is None
    cache.put(("direct", ("rm", "-rf", "x"), "/repo"), {"returncode": 0}, mutating=True)
    assert cache.get(("direct", ("rm", "-rf", "x"), "/repo")) is None