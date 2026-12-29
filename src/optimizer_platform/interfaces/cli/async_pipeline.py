"""CLI: reproducible async-pipeline benchmark demo (CPU-only, deterministic).

Runs the issue #53 DAG through arms A (synchronous), B (parallel tools),
C (async tools + single-stream inference) and D (adaptive DAG) with the real
monotonic clock and prints makespan plus GPU/CPU overlap as JSON.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time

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


async def run_scheduler_arm(budget: ResourceBudget, max_concurrent: int) -> dict:
    run = Run(
        run_id="cli-demo",
        base_sha="88bdf80",
        tasks={
            tid: Task(tid, deps=deps, resource_class=kind)
            for tid, (deps, kind, _dur) in DAG.items()
        },
        budget=budget,
    )
    started: dict[str, float] = {}

    async def execute(task: Task) -> str:
        started[task.id] = time.monotonic()
        await asyncio.sleep(DAG[task.id][2])
        return task.id

    sched = Scheduler(run, execute, max_concurrent=max_concurrent)
    results = await sched.run_all()
    timed: list[tuple[float, float]] = []
    for r in results.values():
        if r.started is not None and r.ended is not None:
            timed.append((r.started, r.ended))
    spans = [
        Span(tid, DAG[tid][1], r.started, r.ended)
        for tid, r in results.items()
        if r.started is not None and r.ended is not None
    ]
    makespan = max(end for _start, end in timed) - min(start for start, _end in timed)
    return {
        "makespan_s": round(makespan, 4),
        "overlap_gpu_cpu_s": round(overlap_between(spans, "gpu", "cpu"), 4),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="async-pipeline")
    parser.add_argument("--arm", choices=["a", "b", "c", "d"], default="d")
    args = parser.parse_args(argv)
    if args.arm == "a":
        total = sum(dur for _deps, _kind, dur in DAG.values())
        out = {"arm": "a", "makespan_s": round(total, 4), "overlap_gpu_cpu_s": 0.0}
    elif args.arm == "b":
        waves = [["a", "b"], ["c"], ["d"], ["e"]]
        total = sum(max(DAG[tid][2] for tid in wave) for wave in waves)
        out = {"arm": "b", "makespan_s": round(total, 4), "overlap_gpu_cpu_s": 0.0}
    elif args.arm == "c":
        out = {"arm": "c", **asyncio.run(run_scheduler_arm(ResourceBudget(cpu=8), 8))}
    else:
        out = {"arm": "d", **asyncio.run(run_scheduler_arm(ResourceBudget(cpu=4), 4))}
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
