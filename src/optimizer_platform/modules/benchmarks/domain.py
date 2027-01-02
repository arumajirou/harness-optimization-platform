"""Benchmark completeness accounting; no SDK, filesystem, or promotion authority."""

from __future__ import annotations

from optimizer_platform.contracts.benchmark import (
    BenchmarkConfig,
    BenchmarkResult,
    TaskScore,
)


def summarize(
    config: BenchmarkConfig,
    scores: list[TaskScore],
    *,
    returncode: int = 0,
    timed_out: bool = False,
    elapsed_seconds: float | None = None,
) -> BenchmarkResult:
    config.validate()
    seen: set[str] = set()
    for task in scores:
        if task.task_id not in config.task_ids or task.task_id in seen:
            raise ValueError(f"unexpected or duplicate task: {task.task_id}")
        seen.add(task.task_id)
    completed = sum(t.score is not None and t.error is None for t in scores)
    reasons = []
    if seen != set(config.task_ids):
        reasons.append("missing_tasks")
    if any(t.error or t.score is None for t in scores):
        reasons.append("unscored_or_failed_tasks")
    status = "INCONCLUSIVE" if reasons else "COMPLETED"
    if returncode:
        status = "ERROR"
        reasons.append("native_process_failed")
    if timed_out:
        status = "TIMED_OUT"
        reasons.append("deadline_exceeded")
    cost = (
        sum(t.cost_micro_usd or 0 for t in scores)
        if completed == len(config.task_ids)
        and all(t.cost_micro_usd is not None for t in scores)
        else None
    )
    return BenchmarkResult(
        suite=config.suite,
        run_id=config.run_id,
        revision=config.revision,
        model=config.model,
        status=status,
        expected=len(config.task_ids),
        completed=completed,
        metrics={
            "accuracy": sum(t.score or 0 for t in scores if not t.error)
            / len(config.task_ids),
            "coverage": completed / len(config.task_ids),
        },
        tasks=tuple(scores),
        reasons=tuple(reasons),
        cost_micro_usd=cost,
        elapsed_seconds=elapsed_seconds,
    )
