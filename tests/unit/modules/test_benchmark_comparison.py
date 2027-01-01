"""B04/B05 RED controls: persistence + comparison/non-inferiority gates."""
from __future__ import annotations

from pathlib import Path

import pytest

from optimizer_platform.contracts.benchmark import BenchmarkResult, TaskScore
from optimizer_platform.modules.benchmarks.comparison import (
    ResultStore,
    evaluate_noninferiority,
    paired_task_diffs,
)


def _result(suite: str = "s", run_id: str = "r1") -> BenchmarkResult:
    return BenchmarkResult(
        suite=suite,
        run_id=run_id,
        revision="rev1",
        model="m",
        status="completed",
        expected=2,
        completed=2,
        metrics={"acc": 0.5},
        tasks=(
            TaskScore(task_id="t1", score=0.6),
            TaskScore(task_id="t2", score=0.4),
        ),
    )


def test_store_roundtrip_and_history(tmp_path: Path) -> None:
    store = ResultStore(tmp_path / "store")
    store.save(_result())
    store.save(_result(run_id="r2"))
    history = store.history("s")
    assert [r.run_id for r in history] == ["r1", "r2"]
    assert all(r.metrics["acc"] == 0.5 for r in history)


def test_paired_diffs_align_tasks() -> None:
    a = _result()
    b = _result()
    diffs = paired_task_diffs(a, b)
    assert diffs == pytest.approx([0.0, 0.0])  # identical → zero diffs, aligned
    b2 = BenchmarkResult(
        suite="s", run_id="r3", revision="rev1", model="m", status="completed",
        expected=2, completed=2, metrics={"acc": 0.5},
        tasks=(
            TaskScore(task_id="t1", score=0.7),
            TaskScore(task_id="t2", score=0.3),
        ),
    )
    assert paired_task_diffs(a, b2) == pytest.approx([-0.1, 0.1])


def test_paired_diffs_reject_misaligned_tasks() -> None:
    b = _result()
    b = BenchmarkResult(
        suite="s", run_id="r3", revision="rev1", model="m", status="completed",
        expected=1, completed=1, metrics={"acc": 0.5},
        tasks=(TaskScore(task_id="t9", score=0.5),),
    )
    with pytest.raises(ValueError):
        paired_task_diffs(_result(), b)


def test_noninferiority_pass_and_regression() -> None:
    ok = evaluate_noninferiority([0.01, 0.02, 0.0, -0.01], margin=0.05)
    assert ok["passed"] is True
    bad = evaluate_noninferiority([-0.2, -0.21, -0.19, -0.2], margin=0.05)
    assert bad["passed"] is False


def test_insufficient_samples_rejected() -> None:
    with pytest.raises(ValueError):
        evaluate_noninferiority([0.1], margin=0.05)