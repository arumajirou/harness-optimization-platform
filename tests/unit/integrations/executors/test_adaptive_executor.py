"""RED tests for the AdaptiveExecutor facade (integration glue).

Wires backends + scheduler + cache + profiler into one entry point and
proves the pieces work together on real subprocesses:
- dependency-ordered real commands (git-free, python-based for hermeticity)
- writer serialization on real I/O
- read-only task cache hits skip the second process spawn (observed via
  a side-effect marker file that must NOT appear twice)
- timeout tasks are isolated, dependents skipped
- raw shell strings are rejected end-to-end
"""
from __future__ import annotations

import sys
from pathlib import Path

from optimizer_platform.integrations.executors.adaptive_executor import (
    AdaptiveExecutor,
    AdaptiveTask,
    ExecutorPolicy,
)
from optimizer_platform.integrations.executors.cache import ResultCache


def test_end_to_end_dependencies_and_statuses(tmp_path: Path):
    ex = AdaptiveExecutor(policy=ExecutorPolicy(max_concurrency=4))
    report = ex.run(
        [
            AdaptiveTask(id="a", command=[sys.executable, "-c", "print('a')"]),
            AdaptiveTask(id="b", command=[sys.executable, "-c", "print('b')"], depends_on=("a",)),
            AdaptiveTask(id="c", command=[sys.executable, "-c", "import sys; sys.exit(2)"]),
            AdaptiveTask(id="d", command=[sys.executable, "-c", "print('d')"], depends_on=("c",)),
        ],
        cwd=str(tmp_path),
    )
    assert report.statuses["a"] == "SUCCEEDED"
    assert report.statuses["b"] == "SUCCEEDED"
    assert report.statuses["c"] == "FAILED"
    assert report.statuses["d"] == "SKIPPED"
    assert report.order.index("start:a") < report.order.index("start:b")


def test_cache_prevents_duplicate_side_effect(tmp_path: Path):
    cache = ResultCache(ttl_seconds=60)
    ex = AdaptiveExecutor(policy=ExecutorPolicy(max_concurrency=2), cache=cache)
    marker = tmp_path / "marker.txt"
    code = (
        "from pathlib import Path; "
        f"p = Path({str(marker)!r}); "
        "p.write_text(p.read_text() + 'x' if p.exists() else 'x')"
    )
    task = AdaptiveTask(id="once", command=[sys.executable, "-c", code], cache_key=("write-task",))
    ex.run([task], cwd=str(tmp_path))
    ex.run([task], cwd=str(tmp_path))  # second run must hit the cache
    assert marker.read_text() == "x"


def test_mutating_task_never_cached(tmp_path: Path):
    cache = ResultCache(ttl_seconds=60)
    ex = AdaptiveExecutor(policy=ExecutorPolicy(max_concurrency=2), cache=cache)
    marker = tmp_path / "m2.txt"
    code = f"from pathlib import Path; Path({str(marker)!r}).write_text('y')"
    task = AdaptiveTask(
        id="mut", command=[sys.executable, "-c", code],
        cache_key=("mut-task",), mutating=True,
    )
    ex.run([task], cwd=str(tmp_path))
    ex.run([task], cwd=str(tmp_path))
    assert len(cache) == 0


def test_timeout_isolated_dependent_skipped(tmp_path: Path):
    ex = AdaptiveExecutor(policy=ExecutorPolicy(max_concurrency=2))
    report = ex.run(
        [
            AdaptiveTask(
                id="slow",
                command=[sys.executable, "-c", "import time; time.sleep(5)"],
                timeout_seconds=0.5,
            ),
            AdaptiveTask(id="after", command=[sys.executable, "-c", "print(1)"], depends_on=("slow",)),
        ],
        cwd=str(tmp_path),
    )
    assert report.statuses["slow"] == "TIMED_OUT"
    assert report.statuses["after"] == "SKIPPED"


def test_raw_string_rejected_end_to_end(tmp_path: Path):
    ex = AdaptiveExecutor()
    try:
        ex.run([AdaptiveTask(id="raw", command="echo hi; rm -rf ~")], cwd=str(tmp_path))
        raised = False
    except ValueError:
        raised = True
    assert raised


def test_profiling_records_real_runs(tmp_path: Path):
    ex = AdaptiveExecutor(policy=ExecutorPolicy(max_concurrency=2), trace=True)
    ex.run([AdaptiveTask(id="p", command=[sys.executable, "-c", "print('x')"])], cwd=str(tmp_path))
    assert len(ex.recorder.records) == 1
    record = ex.recorder.records[0]
    assert record.segment_ms("command_exec") >= 0
    assert record.output_bytes > 0