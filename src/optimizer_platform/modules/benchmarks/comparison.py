"""B04/B05: benchmark result persistence + paired non-inferiority comparison."""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from optimizer_platform.contracts.benchmark import BenchmarkResult


class ResultStore:
    """Append-only JSON store with deterministic insertion-ordered history."""

    def __init__(self, directory: Path) -> None:
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.index = self.dir / "index.jsonl"

    def save(self, result: BenchmarkResult) -> None:
        payload = result.to_payload()
        path = self.dir / f"{result.run_id}.json"
        path.write_text(json.dumps(payload, indent=2, sort_keys=True))
        with self.index.open("a") as handle:
            handle.write(json.dumps({"run_id": result.run_id, "suite": result.suite}) + "\n")

    def history(self, suite: str) -> list[BenchmarkResult]:
        if not self.index.exists():
            return []
        out: list[BenchmarkResult] = []
        for line in self.index.read_text().splitlines():
            if not line.strip():
                continue
            entry = json.loads(line)
            if entry["suite"] != suite:
                continue
            path = self.dir / f"{entry['run_id']}.json"
            if path.exists():
                out.append(BenchmarkResult.from_payload(json.loads(path.read_text())))
        return out


def paired_task_diffs(a: BenchmarkResult, b: BenchmarkResult) -> list[float]:
    """Paired per-task score diffs (a - b), aligned by task_id; fail closed."""
    ta = {t.task_id: t.score for t in a.tasks}
    tb = {t.task_id: t.score for t in b.tasks}
    if set(ta) != set(tb):
        raise ValueError("task id mismatch: results not paired")
    diffs: list[float] = []
    for k in ta:
        sa, sb = ta[k], tb[k]
        if sa is None or sb is None:
            raise ValueError(f"task {k}: missing score in one run")
        diffs.append(sa - sb)
    return diffs


def evaluate_noninferiority(diffs: list[float], margin: float) -> dict[str, Any]:
    """Normal-approx one-sided 95% lower bound vs -margin; n>=2 required."""
    n = len(diffs)
    if n < 2:
        raise ValueError("insufficient paired samples for confidence bound")
    if margin < 0:
        raise ValueError("margin must be non-negative")
    mean = sum(diffs) / n
    var = sum((d - mean) ** 2 for d in diffs) / (n - 1)
    se = math.sqrt(var) / math.sqrt(n)
    lower = mean - 1.96 * se
    return {"mean": mean, "se": se, "lower": lower, "passed": lower >= -margin}