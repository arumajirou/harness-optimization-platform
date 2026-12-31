"""Tests for the bounded optimization loop (mission §4).

Synthetic observers keep the tests deterministic; the loop contract
(accept only on measured improvement + correctness, rollback otherwise,
bounded rounds, atomic checkpoint) is what is under test.
"""
from __future__ import annotations

import json
from pathlib import Path

from optimizer_platform.integrations.executors.tuning_loop import (
    MAX_ROUND_BUDGET,
    Candidate,
    Observation,
    OptimizationLoop,
)

BASE = Candidate(backend_name="direct", concurrency=4)
FAST = Candidate(backend_name="direct", concurrency=8)
SLOW = Candidate(backend_name="bash_nonlogin", concurrency=1)


def _obs(candidate: Candidate, samples: list[float], ok: bool = True) -> Observation:
    return Observation(
        candidate=candidate,
        samples_ms=samples,
        correctness_ok=ok,
        failure_rate=0.0 if ok else 0.5,
    )


def _observer(table: dict[Candidate, list[float]]):
    def observe(candidate, workloads, cwd):
        return _obs(candidate, table[candidate])

    return observe


def test_accepts_measured_improvement(tmp_path: Path):
    loop = OptimizationLoop(
        candidates=[BASE, FAST],
        workloads=[("true",)],
        checkpoint_path=tmp_path / "checkpoint.json",
    )
    report = loop.run(_observer({BASE: [100.0, 101.0], FAST: [60.0, 61.0]}), cwd=".")
    assert report.accepted == FAST
    assert any("ACCEPT" in d for d in report.decisions)
    state = json.loads((tmp_path / "checkpoint.json").read_text())
    assert state["accepted"] == {"backend": "direct", "concurrency": 8}


def test_rollback_when_candidate_worse():
    loop = OptimizationLoop(candidates=[BASE, SLOW], workloads=[("true",)])
    report = loop.run(_observer({BASE: [50.0], SLOW: [90.0]}), cwd=".")
    assert report.accepted == BASE
    assert any("REJECT" in d for d in report.decisions)


def test_correctness_regression_never_accepted():
    loop = OptimizationLoop(candidates=[BASE, FAST], workloads=[("true",)])

    def observe(candidate, workloads, cwd):
        if candidate == FAST:
            return _obs(candidate, [10.0], ok=False)  # fast but wrong
        return _obs(candidate, [100.0])

    report = loop.run(observe, cwd=".")
    assert report.accepted == BASE


def test_rounds_bounded():
    import pytest

    with pytest.raises(ValueError):
        OptimizationLoop(candidates=[BASE], workloads=[("true",)], max_rounds=MAX_ROUND_BUDGET + 1)


def test_deterministic_decisions():
    table = {BASE: [100.0, 102.0], FAST: [97.0, 99.0]}  # within 5% → reject
    a = OptimizationLoop(candidates=[BASE, FAST], workloads=[("true",)]).run(
        _observer(table), cwd="."
    )
    b = OptimizationLoop(candidates=[BASE, FAST], workloads=[("true",)]).run(
        _observer(table), cwd="."
    )
    assert a.decisions == b.decisions
    assert a.accepted == BASE


def test_independent_judge_injection():
    calls: list[str] = []

    def strict_judge(baseline, candidate):
        calls.append(f"{baseline.candidate.as_dict()}->{candidate.candidate.as_dict()}")
        return (False, "independent reviewer veto")

    loop = OptimizationLoop(
        candidates=[BASE, FAST], workloads=[("true",)], judge=strict_judge
    )
    report = loop.run(_observer({BASE: [100.0], FAST: [10.0]}), cwd=".")
    assert report.accepted == BASE  # veto honored despite 10x speedup
    assert calls == [
        "{'backend': 'direct', 'concurrency': 4}->{'backend': 'direct', 'concurrency': 8}"
    ]


def test_tail_rescue_accepted():
    loop = OptimizationLoop(candidates=[BASE, FAST], workloads=[("true",)])
    # equal p50 but much better p95 → tail rescue
    report = loop.run(
        _observer({BASE: [50.0, 50.0, 200.0], FAST: [50.0, 50.0, 55.0]}), cwd="."
    )
    assert report.accepted == FAST