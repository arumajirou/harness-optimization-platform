"""Parallel test-execution optimizer (mission: wait-time optimization §7/§8).

Reuses the existing scheduler, tuning loop, correctness judging and
telemetry — no new framework:

1. collect test files (``pytest --collect-only -q``)
2. shard them deterministically into ``concurrency`` groups
3. run each group as one pytest subprocess through the dependency-aware
   Scheduler (CPU concurrency ≤ 8, one log writer per shard)
4. feed per-level wall times into ``OptimizationLoop`` as Candidates;
   the loop's judge accepts only measured improvement over the serial
   baseline with zero correctness regressions
5. emit telemetry events per level and write a checkpoint + summary JSON

Usage:
  .venv/bin/python scripts/run_tests_parallel.py \
      --test-dir tests/unit/integrations/executors \
      --evidence <dir> [--levels 1,2,4,8]
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from optimizer_platform.integrations.executors.scheduler import (
    Scheduler,
    SchedulerPolicy,
    ScheduleTask,
)
from optimizer_platform.integrations.executors.telemetry import (
    TelemetryRecord,
    TelemetrySink,
    command_fingerprint,
    new_trace_ids,
)
from optimizer_platform.integrations.executors.tuning_loop import (
    Candidate,
    Observation,
    OptimizationLoop,
)

_PASSED_RE = re.compile(r"(\d+) passed")
_FAILED_RE = re.compile(r"(\d+) failed")


def collect_files(test_dir: str, python: str) -> list[str]:
    completed = subprocess.run(
        [python, "-m", "pytest", test_dir, "--collect-only", "-q", "-p", "no:cacheprovider"],
        capture_output=True,
        text=True,
        cwd=str(REPO),
        timeout=120,
        check=False,
        env={"PYTHONPATH": "src", "PATH": "/usr/bin:/bin"},
    )
    files = []
    for line in completed.stdout.splitlines():
        # two pytest -q formats exist: "path::test" and "path: count"
        head = line.split("::", 1)[0].split(":", 1)[0].strip()
        if head.startswith("tests/") and head.endswith(".py"):
            files.append(head)
    # deterministic, stable order
    return sorted(set(files))


def _shard(files: list[str], level: int) -> list[list[str]]:
    if level <= 1:
        return [files]
    # contiguous balanced chunks; remainder spread deterministically
    base, extra = divmod(len(files), level)
    shards, start = [], 0
    for i in range(level):
        size = base + (1 if i < extra else 0)
        shards.append(files[start : start + size])
        start += size
    return [s for s in shards if s]


def run_shards(
    files: list[str], level: int, evidence: Path, python: str
) -> tuple[list[float], bool, int, dict]:
    shards = _shard(files, level)
    logs = evidence / f"shards-l{level}-{uuid.uuid4().hex[:6]}"
    logs.mkdir(parents=True, exist_ok=True)

    def runner(task: ScheduleTask, cancel) -> dict:
        shard_files = task.command  # type: ignore[assignment]
        log_path = logs / f"{task.id}.log"
        t0 = time.monotonic()
        with log_path.open("w", encoding="utf-8") as log:
            completed = subprocess.run(
                [python, "-m", "pytest", *shard_files, "-o", "addopts=", "-q",
                 "-p", "no:cacheprovider"],
                stdout=log,
                stderr=subprocess.STDOUT,
                cwd=str(REPO),
                timeout=600,
                check=False,
                env={"PYTHONPATH": "src", "PATH": "/usr/bin:/bin",
                     "HOME": str(Path.home())},
            )
        text = log_path.read_text(encoding="utf-8", errors="replace")
        passed = int(_PASSED_RE.search(text).group(1)) if _PASSED_RE.search(text) else 0
        failed = int(_FAILED_RE.search(text).group(1)) if _FAILED_RE.search(text) else 0
        return {
            "returncode": completed.returncode,
            "stdout": "",
            "stderr": text[-500:],
            "timed_out": False,
            "wall_ms": (time.monotonic() - t0) * 1000,
            "passed": passed,
            "failed": failed,
        }

    tasks = [
        ScheduleTask(id=f"shard{i}", command=shard, writer=(i == 0))
        for i, shard in enumerate(shards)
    ]
    scheduler = Scheduler(policy=SchedulerPolicy(max_concurrency=min(level, 8)))
    t_start = time.monotonic()
    report = scheduler.run(tasks, runner)
    wall_ms = (time.monotonic() - t_start) * 1000
    oks = report.all_succeeded and all(
        (r.get("failed") == 0) for r in report.outcomes.values()
    )
    total_passed = sum(int(r.get("passed", 0)) for r in report.outcomes.values())
    return [float(wall_ms)], oks, total_passed, report.outcomes  # type: ignore[return-value]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--test-dir", default="tests/unit/integrations/executors")
    parser.add_argument("--evidence", required=True)
    parser.add_argument("--levels", default="1,2,4,8")
    args = parser.parse_args()
    evidence = Path(args.evidence)
    evidence.mkdir(parents=True, exist_ok=True)
    python = str(REPO / ".venv/bin/python")
    levels = [int(x) for x in args.levels.split(",")]

    files = collect_files(args.test_dir, python)
    if not files:
        print("no test files collected", file=sys.stderr)
        return 1

    sink = TelemetrySink(evidence / "test-run-telemetry.jsonl")
    per_level: dict[int, dict] = {}

    def observe(candidate: Candidate, workloads, cwd):  # type: ignore[no-untyped-def]
        level = candidate.concurrency
        walls, ok, passed, outcomes = run_shards(files, level, evidence, python)  # type: ignore[misc]
        trace_id, span_id = new_trace_ids()
        sink.emit(
            TelemetryRecord(
                correlation_id=uuid.uuid4().hex,
                consumer="test-runner",
                backend="pytest-shards",
                wall_ms=round(walls[0], 3),
                success=ok,
                output_bytes=len(json.dumps(outcomes, default=str)),
                task_id=f"level-{level}",
                command_sha256=command_fingerprint(files),
                event="test_run",
                trace_id=trace_id,
                span_id=span_id,
                exit_code=0 if ok else 1,
            )
        )
        per_level[level] = {
            "wall_ms": round(walls[0], 1),
            "correctness_ok": ok,
            "passed_total": passed,
            "shards": len(_shard(files, level)),
        }
        return Observation(
            candidate=candidate,
            samples_ms=walls,
            correctness_ok=ok,
            failure_rate=0.0 if ok else 1.0,
        )

    candidates = [Candidate(backend_name="pytest-shards", concurrency=level) for level in levels]
    loop = OptimizationLoop(
        candidates=candidates,
        workloads=files,
        max_rounds=1,
        checkpoint_path=evidence / "test-parallel-checkpoint.json",
    )
    report = loop.run(observe, cwd=str(REPO))

    baseline = per_level[levels[0]]
    summary = {
        "test_dir": args.test_dir,
        "files": len(files),
        "per_level": per_level,
        "baseline_serial_ms": baseline["wall_ms"],
        "selected": report.accepted.as_dict() if report.accepted else None,
        "decisions": report.decisions,
        "speedup_vs_serial": round(
            baseline["wall_ms"] / max(per_level[report.accepted.concurrency]["wall_ms"], 1e-9), 2
        )
        if report.accepted
        else None,
        "correctness": {
            "serial_passed": baseline["passed_total"],
            "selected_passed": per_level[report.accepted.concurrency]["passed_total"]
            if report.accepted
            else None,
        },
    }
    (evidence / "test-parallel-summary.json").write_text(
        json.dumps(summary, indent=2) + "\n"
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())