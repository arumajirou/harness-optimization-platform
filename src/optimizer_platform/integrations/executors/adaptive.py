"""Adaptive backend/concurrency selection (mission §4C/§4F).

Correctness-first: a candidate that changes outputs, exit codes or
cancellation behaviour is rejected before latency is considered
(:class:`CorrectnessGate`).  Concurrency comes from *measured* workload
performance: the smallest level whose median is within tolerance of the
best, after dropping levels with a materially worse tail.  Search over
policy knobs is bounded (``max_trials``) and deterministic under a seed;
Optuna is reused only when the optional extra is installed (see
``integrations/optimizers/optuna_adapter.py``), never required.
"""
from __future__ import annotations

import random
import statistics
from dataclasses import dataclass, field
from itertools import product
from typing import Any, Callable, Mapping, Sequence

from optimizer_platform.integrations.executors.backends import ExecutionBackend


def choose_backend(
    *, structured: bool, needs_shell: bool, nonlogin_broken: bool = False
) -> ExecutionBackend:
    if not structured:
        raise ValueError(
            "raw shell strings require an explicit bash backend; they are "
            "never auto-reinterpreted as argv"
        )
    if not needs_shell:
        return ExecutionBackend.DIRECT
    if nonlogin_broken:
        return ExecutionBackend.BASH_LOGIN  # compatibility fallback only
    return ExecutionBackend.BASH_NONLOGIN


def _median(samples: Sequence[float]) -> float:
    return statistics.median(samples)


def _p95(samples: Sequence[float]) -> float:
    ordered = sorted(samples)
    if len(ordered) == 1:
        return ordered[0]
    index = 0.95 * (len(ordered) - 1)
    lower = int(index)
    upper = min(lower + 1, len(ordered) - 1)
    weight = index - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def choose_concurrency(
    measurements: Mapping[int, Sequence[float]],
    *,
    tolerance: float = 0.05,
    tail_limit: float = 2.0,
) -> int:
    """Smallest concurrency within ``tolerance`` of the best median, after
    rejecting levels whose p95 exceeds ``tail_limit`` × the best p95."""
    if not measurements:
        raise ValueError("measurements must not be empty")
    medians = {level: _median(samples) for level, samples in measurements.items()}
    p95s = {level: _p95(samples) for level, samples in measurements.items()}
    # tail filter first: a level with a materially worse p95 is ineligible
    # no matter how good its median looks
    best_p95 = min(p95s.values())
    survivors = [
        level
        for level in sorted(medians)
        if p95s[level] <= best_p95 * tail_limit
    ] or sorted(medians)
    best_median = min(medians[level] for level in survivors)
    eligible = [
        level
        for level in survivors
        if medians[level] <= best_median * (1 + tolerance)
    ]
    if not eligible:
        eligible = [min(survivors, key=lambda level: medians[level])]
    return min(eligible)


@dataclass(frozen=True)
class CorrectnessGate:
    def accept(
        self, baseline: Mapping[str, Any], candidate: Mapping[str, Any]
    ) -> bool:
        for key in ("returncode", "stdout", "stderr"):
            if baseline.get(key) != candidate.get(key):
                return False
        if bool(baseline.get("cancelled")) != bool(candidate.get("cancelled")):
            return False
        return True


@dataclass(frozen=True)
class AdaptivePlan:
    parameters: Mapping[str, Any]
    score: float | None = None


@dataclass(frozen=True)
class SearchResult:
    best: AdaptivePlan
    trials: int
    history: tuple[AdaptivePlan, ...] = field(default=())


def search_policy(
    space: Mapping[str, Sequence[Any]],
    *,
    seed: int = 0,
    max_trials: int = 16,
    objective: Callable[[Mapping[str, Any]], float] | None = None,
) -> SearchResult:
    """Bounded deterministic search; ``objective`` maps a parameter combo to
    a cost (lower is better).  Without an objective the first draw wins,
    keeping the search reproducible for tests and dry runs."""
    keys = list(space)
    if not keys:
        raise ValueError("parameter space must not be empty")
    rng = random.Random(seed)
    history: list[AdaptivePlan] = []
    best: AdaptivePlan | None = None
    trials = 0
    while trials < max_trials:
        combo = {key: rng.choice(space[key]) for key in keys}
        plan = AdaptivePlan(parameters=combo)
        trials += 1
        history.append(plan)
        if objective is None:
            best = plan
            break
        score = objective(combo)
        plan = AdaptivePlan(parameters=combo, score=score)
        history[-1] = plan
        if best is None or score < best.score:  # type: ignore[operator]
            best = plan
    assert best is not None
    return SearchResult(best=best, trials=trials, history=tuple(history))