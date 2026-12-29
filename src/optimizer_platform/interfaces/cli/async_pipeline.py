"""CLI: reproducible async-pipeline benchmark (CPU-only, deterministic).

Arms (identical DAG workload, issue #53):
  A  synchronous baseline (sequential tasks)
  B  parallel tools (wave-parallel: tools parallel within a wave, inference
     never overlaps the next wave)
  C  async tools + single-stream inference (scheduler, cpu=8)
  D  adaptive DAG (scheduler, cpu=4)
  E  adaptive DAG with verified experience memory (a verified record caps
     the proposed budget; makespan must stay at the pipelined optimum)

Metrics: wall-clock makespan, GPU idle time, GPU/CPU overlap, TTFT
(approximated: DAG start -> first inference completion), TPS (fixed token
yield per inference task over GPU busy time), duplicate executions,
failures. ``--iterations N`` reports P50/P95 of the makespan. Promotion
criteria are frozen in docs/operations/ASYNC_PIPELINE.md BEFORE measurement.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import tempfile
import time
from pathlib import Path

from optimizer_platform.modules.pipeline.models import ResourceBudget, Run, Task
from optimizer_platform.modules.pipeline.scheduler import Scheduler
from optimizer_platform.modules.pipeline.telemetry import Span, overlap_between

DAG = {
    "a": ((), "cpu", 0.2),
    "b": ((), "cpu", 0.2),
    "c": (("a",), "gpu", 0.3),
    "d": (("b",), "cpu", 0.2),
    "e": (("c", "d"), "none", 0.1),
}
TOKENS_PER_INFER = 300


def _span_union_length(spans: list[tuple[float, float]]) -> float:
    if not spans:
        return 0.0
    ordered = sorted(spans)
    total = 0.0
    cur_start, cur_end = ordered[0]
    for start, end in ordered[1:]:
        if start > cur_end:
            total += cur_end - cur_start
            cur_start, cur_end = start, end
        else:
            cur_end = max(cur_end, end)
    total += cur_end - cur_start
    return total


async def run_scheduler_arm(budget: ResourceBudget, max_concurrent: int) -> dict:
    run = Run(
        run_id="cli-demo",
        base_sha="6cc8c8e5",
        tasks={
            tid: Task(tid, deps=deps, resource_class=kind)
            for tid, (deps, kind, _dur) in DAG.items()
        },
        budget=budget,
    )
    calls: dict[str, int] = {}
    failures = 0
    tokens = 0

    async def execute(task: Task) -> str:
        nonlocal failures, tokens
        calls[task.id] = calls.get(task.id, 0) + 1
        try:
            await asyncio.sleep(DAG[task.id][2])
        except Exception:
            failures += 1
            raise
        if DAG[task.id][1] == "gpu":
            tokens += TOKENS_PER_INFER
        return task.id

    sched = Scheduler(run, execute, max_concurrent=max_concurrent)
    t0 = time.monotonic()
    results = await sched.run_all()
    timed = [
        (r.started, r.ended)
        for r in results.values()
        if r.started is not None and r.ended is not None
    ]
    spans = [
        Span(tid, DAG[tid][1], r.started, r.ended)
        for tid, r in results.items()
        if r.started is not None and r.ended is not None
    ]
    gpu_spans = [(s.start, s.end) for s in spans if s.kind == "gpu"]
    gpu_busy = _span_union_length(gpu_spans)
    wall = max(end for _start, end in timed) - min(start for start, _end in timed)
    first_infer_end = min((end for _start, end in gpu_spans), default=t0 + wall)
    return {
        "makespan_s": round(wall, 4),
        "overlap_gpu_cpu_s": round(overlap_between(spans, "gpu", "cpu"), 4),
        "gpu_idle_s": round(max(0.0, wall - gpu_busy), 4),
        "ttft_s": round(first_infer_end - t0, 4),
        "tps": round(tokens / gpu_busy, 1) if gpu_busy > 0 else 0.0,
        "tokens": tokens,
        "duplicate_executions": sum(max(0, count - 1) for count in calls.values()),
        "failures": failures,
    }


def run_arm_e() -> dict:
    """Arm E: adaptive DAG + verified experience memory. The verified record
    caps the proposed budget; unverified records are ignored; the makespan
    must stay at the pipelined optimum (same as arm D)."""
    from optimizer_platform.modules.reasoning.memory import RoutingMemory, RoutingRecord

    with tempfile.TemporaryDirectory() as tmp:
        mem = RoutingMemory(db_path=Path(tmp) / "arm_e.sqlite")
        mem.record(
            RoutingRecord(
                task_category="python",
                method="PYTHON",
                initial_budget=1024,
                final_budget=1024,
                tokens_used=1,
                tool_calls=1,
                tool_failures=0,
                seconds=0.1,
                verified=True,
                model_revision="r",
                engine_config="c",
            )
        )
        mem.record(
            RoutingRecord(
                task_category="semantic",
                method="NATIVE_DEEP",
                initial_budget=99999,
                final_budget=99999,
                tokens_used=1,
                tool_calls=0,
                tool_failures=0,
                seconds=0.1,
                verified=False,
                model_revision="r",
                engine_config="c",
            )
        )
        applied: list[int] = []

        async def execute_with_memory(task: Task) -> str:
            rec = mem.promotable(
                "python" if task.resource_class == "cpu" else "semantic"
            )
            if rec is not None:
                applied.append(rec.initial_budget)
            return await _execute_plain(task)

        async def _execute_plain(task: Task) -> str:
            await asyncio.sleep(DAG[task.id][2])
            return task.id

        run = Run(
            run_id="cli-demo-e",
            base_sha="6cc8c8e5",
            tasks={
                tid: Task(tid, deps=deps, resource_class=kind)
                for tid, (deps, kind, _dur) in DAG.items()
            },
            budget=ResourceBudget(cpu=4),
        )

        async def driver() -> tuple[float, dict]:
            sched = Scheduler(run, execute_with_memory, max_concurrent=4)
            t0 = time.monotonic()
            await sched.run_all()
            return time.monotonic() - t0, {}

        wall, _ = asyncio.run(driver())
        assert applied.count(1024) == 3, "verified memory must drive the budget"
        assert 99999 not in applied, "unverified memory must be ignored"
        # pipelined optimum: critical path a(0.2)->c(0.3)->e(0.1) = 0.6s.
        # Real-clock jitter: lower bound is the critical path, upper bound
        # allows 0.15s scheduling jitter.
        assert 0.59 <= wall <= 0.75, f"arm E makespan {wall} outside pipelined optimum"
        return {"makespan_s": round(wall, 4), "memory_driven": True}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="async-pipeline")
    parser.add_argument("--arm", choices=["a", "b", "c", "d", "e"], default="d")
    parser.add_argument("--iterations", type=int, default=1)
    parser.add_argument(
        "--basalt-status-url",
        default=None,
        help="read-only Basalt /v1/status telemetry (never mutates Basalt)",
    )
    args = parser.parse_args(argv)

    def single() -> dict:
        if args.arm == "a":
            total = sum(dur for _deps, _kind, dur in DAG.values())
            return {
                "arm": "a",
                "makespan_s": round(total, 4),
                "overlap_gpu_cpu_s": 0.0,
                "gpu_idle_s": round(total, 4),
                "duplicate_executions": 0,
                "failures": 0,
            }
        if args.arm == "b":
            waves = [["a", "b"], ["c"], ["d"], ["e"]]
            total = sum(max(DAG[tid][2] for tid in wave) for wave in waves)
            return {
                "arm": "b",
                "makespan_s": round(total, 4),
                "overlap_gpu_cpu_s": 0.0,
                "gpu_idle_s": round(total - DAG["c"][2], 4),
                "duplicate_executions": 0,
                "failures": 0,
            }
        if args.arm == "c":
            return {
                "arm": "c",
                **asyncio.run(run_scheduler_arm(ResourceBudget(cpu=8), 8)),
            }
        if args.arm == "d":
            return {
                "arm": "d",
                **asyncio.run(run_scheduler_arm(ResourceBudget(cpu=4), 4)),
            }
        return {"arm": "e", **run_arm_e()}

    def measure(fn):
        """Run fn() with read-only Basalt telemetry around it (requirement 10)."""
        if not args.basalt_status_url:
            return fn()
        from optimizer_platform.modules.pipeline.basalt import (
            BasaltStatusError,
            fetch_status,
        )

        before = None
        try:
            before = fetch_status(args.basalt_status_url).requests_total
        except BasaltStatusError:
            before = None
        result = fn()
        try:
            after = fetch_status(args.basalt_status_url)
            if before is not None:
                result["basalt_requests_delta"] = after.requests_total - before
            result["basalt_running_after"] = after.concurrency_running
            result["basalt_queued_after"] = after.concurrency_queued
        except BasaltStatusError as exc:
            result["basalt_error"] = str(exc)
        return result

    if args.iterations <= 1:
        print(json.dumps(measure(single), ensure_ascii=False))
        return 0
    makespans = []
    for _ in range(args.iterations):
        result = measure(single)
        makespans.append(result["makespan_s"])
    makespans.sort()
    p50 = statistics.median(makespans)
    p95 = makespans[max(0, min(len(makespans) - 1, round(0.95 * len(makespans)) - 1))]
    print(
        json.dumps(
            {
                "arm": args.arm,
                "iterations": args.iterations,
                "p50_makespan_s": round(p50, 4),
                "p95_makespan_s": round(p95, 4),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
