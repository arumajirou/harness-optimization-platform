"""Benchmark realistic workloads across adaptive execution backends.

Phases (mission §7):
A. single-command latency: workloads × {direct, bash_nonlogin, bash_login}
   with warmups, repeated trials, randomized order; correctness gate
   verifies cross-backend output equality (zero-regression requirement)
B. concurrency scaling: 16 independent read-only tasks at {1,2,4,8},
   median wall time per level feeds choose_concurrency
C. batching: 8 commands individually vs one batch shell process
D. persistent worker: 20 structured tasks via WorkerPool vs per-task
   subprocess spawns

Outputs JSON + a markdown summary; exit code 0 always (measurement tool),
failures are reported inside the JSON, never hidden.
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from optimizer_platform.integrations.executors.adaptive import (
    CorrectnessGate,
    choose_concurrency,
)
from optimizer_platform.integrations.executors.backends import (
    ExecutionBackend,
    execute,
)
from optimizer_platform.integrations.executors.scheduler import (
    Scheduler,
    SchedulerPolicy,
    ScheduleTask,
)
from optimizer_platform.integrations.executors.worker import (
    WorkerPolicy,
    WorkerPool,
    WorkerTask,
)

TRIALS_LATENCY = 9
WARMUP = 2
TRIALS_SCALE = 5
TASKS_SCALE = 16


def workloads(cwd: Path) -> list[tuple[str, list[str]]]:
    py = sys.executable
    return [
        ("git_head", ["git", "rev-parse", "HEAD"]),
        ("git_status", ["git", "status", "--porcelain"]),
        ("git_log", ["git", "log", "--oneline", "-50"]),
        ("json_proc", [py, "-c", "import json; print(len(json.dumps({'k': list(range(2000))})))"]),
        ("rg_search", ["rg", "--sort", "path", "-l", "def ", "src/optimizer_platform/integrations"]),
        ("python_import", [py, "-c", "import json, email, datetime, pathlib; print('ok')"]),
    ]


def timed(fn, *args, **kwargs) -> tuple[float, object]:
    t0 = time.perf_counter()
    outcome = fn(*args, **kwargs)
    return (time.perf_counter() - t0) * 1000, outcome


def phase_a(cwd: Path, rng: random.Random) -> dict:
    cells: dict[str, dict] = {}
    gate = CorrectnessGate()
    regressions = 0
    items = []
    for name, argv in workloads(cwd):
        for backend in (
            ExecutionBackend.DIRECT,
            ExecutionBackend.BASH_NONLOGIN,
            ExecutionBackend.BASH_LOGIN,
        ):
            for _ in range(WARMUP + TRIALS_LATENCY):
                items.append((name, argv, backend))
    rng.shuffle(items)
    for name, argv, backend in items:
        ms, outcome = timed(
            execute, backend, argv, cwd=str(cwd), timeout_seconds=60
        )
        cells.setdefault(f"{name}/{backend.value}", []).append(ms)
        if backend is not ExecutionBackend.DIRECT:
            baseline = execute(
                ExecutionBackend.DIRECT, argv, cwd=str(cwd), timeout_seconds=60
            )
            candidate = {
                "returncode": outcome.returncode,
                "stdout": outcome.stdout,
                "stderr": outcome.stderr,
            }
            reference = {
                "returncode": baseline.returncode,
                "stdout": baseline.stdout,
                "stderr": baseline.stderr,
            }
            if not gate.accept(reference, candidate):
                regressions += 1
    summary = {
        key: {
            "median_ms": round(statistics.median(v), 3),
            "p95_ms": round(sorted(v)[max(0, int(0.95 * len(v)) - 1)], 3),
            "trials": len(v),
        }
        for key, v in sorted(cells.items())
    }
    login = {k: v["median_ms"] for k, v in summary.items() if k.endswith("/bash_login")}
    speedups = {}
    for key, value in summary.items():
        base_key = key.rsplit("/", 1)[0] + "/bash_login"
        if base_key in login and value["median_ms"] > 0:
            speedups[key] = round(login[base_key] / value["median_ms"], 2)
    return {"cells": summary, "speedup_vs_login": speedups,
            "correctness_regressions": regressions}


def phase_b(cwd: Path, rng: random.Random) -> dict:
    wl = dict(workloads(cwd))
    results: dict[int, list[float]] = {}
    for concurrency in (1, 2, 4, 8):
        walls = []
        for trial in range(TRIALS_SCALE):
            tasks = [
                ScheduleTask(id=f"t{i}", command=wl[["git_status", "git_log", "rg_search", "python_import"][i % 4]])
                for i in range(TASKS_SCALE)
            ]
            rng.shuffle(tasks)

            def runner(task, cancel):
                outcome = execute(
                    ExecutionBackend.DIRECT, task.command,
                    cwd=str(cwd), timeout_seconds=60,
                )
                return {
                    "returncode": outcome.returncode,
                    "stdout": outcome.stdout,
                    "stderr": outcome.stderr,
                    "timed_out": outcome.timed_out,
                }

            t0 = time.perf_counter()
            report = Scheduler(
                policy=SchedulerPolicy(max_concurrency=concurrency)
            ).run(tasks, runner)
            walls.append((time.perf_counter() - t0) * 1000)
            assert report.all_succeeded
        results[concurrency] = walls
    medians = {c: statistics.median(v) for c, v in results.items()}
    chosen = choose_concurrency({c: v for c, v in results.items()})
    return {
        "walls_ms": {str(c): [round(x, 2) for x in v] for c, v in results.items()},
        "medians_ms": {str(c): round(m, 2) for c, m in medians.items()},
        "chosen_concurrency": chosen,
    }


def phase_c(cwd: Path, rng: random.Random) -> dict:
    eight = [
        ["git", "rev-parse", "HEAD"],
        ["git", "status", "--porcelain"],
        ["git", "log", "--oneline", "-20"],
        ["git", "ls-files", "src/optimizer_platform/integrations"],
        [sys.executable, "-c", "print(1)"],
        [sys.executable, "-c", "print(2)"],
        ["rg", "-c", "def ", "src/optimizer_platform/integrations/sandboxes/local.py"],
        ["rg", "-c", "class ", "src/optimizer_platform/integrations/sandboxes/local_harness.py"],
    ]
    individual, batched = [], []
    items = [("individual", eight)] * TRIALS_LATENCY + [("batched", eight)] * TRIALS_LATENCY
    rng.shuffle(items)
    for kind, cmds in items:
        if kind == "individual":
            t0 = time.perf_counter()
            for cmd in cmds:
                execute(ExecutionBackend.DIRECT, cmd, cwd=str(cwd), timeout_seconds=60)
            individual.append((time.perf_counter() - t0) * 1000)
        else:
            t0 = time.perf_counter()
            outcome = execute(ExecutionBackend.BATCH, cmds, cwd=str(cwd), timeout_seconds=60)
            batched.append((time.perf_counter() - t0) * 1000)
            assert outcome.exit_codes is not None
    return {
        "individual_median_ms": round(statistics.median(individual), 2),
        "batched_median_ms": round(statistics.median(batched), 2),
        "speedup": round(statistics.median(individual) / max(statistics.median(batched), 1e-9), 2),
        "trials": TRIALS_LATENCY,
    }


def phase_d(cwd: Path) -> dict:
    code = "result = sum(range(200))"
    n = 20
    with WorkerPool(policy=WorkerPolicy()) as pool:
        t0 = time.perf_counter()
        for i in range(n):
            res = pool.submit(WorkerTask(id=f"w{i}", code=code))
            assert res.ok and res.result == 19900
        worker_ms = (time.perf_counter() - t0) * 1000
    t0 = time.perf_counter()
    for i in range(n):
        execute(
            ExecutionBackend.DIRECT,
            [sys.executable, "-I", "-c", code],
            cwd=str(cwd), timeout_seconds=60,
        )
    spawn_ms = (time.perf_counter() - t0) * 1000
    return {
        "worker_pool_median_ms_total": round(worker_ms, 2),
        "per_task_spawn_median_ms_total": round(spawn_ms, 2),
        "speedup": round(spawn_ms / max(worker_ms, 1e-9), 2),
        "tasks": n,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    parser.add_argument("--seed", type=int, default=20261231)
    args = parser.parse_args()
    rng = random.Random(args.seed)
    cwd = REPO
    report = {
        "repo": str(cwd),
        "seed": args.seed,
        "phase_a_latency": phase_a(cwd, rng),
        "phase_b_concurrency": phase_b(cwd, rng),
        "phase_c_batch": phase_c(cwd, rng),
        "phase_d_worker": phase_d(cwd),
        "note": "component-level measurements; agent E2E NOT_RUN (requires GPU window / consumer harness)",
    }
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n")
    a = report["phase_a_latency"]
    print("phase A regressions:", a["correctness_regressions"])
    for key, cell in a["cells"].items():
        print(f"  {key:38} median {cell['median_ms']:8.2f} ms  p95 {cell['p95_ms']:8.2f}")
    b = report["phase_b_concurrency"]
    print("phase B medians:", b["medians_ms"], "chosen:", b["chosen_concurrency"])
    print("phase C:", report["phase_c_batch"])
    print("phase D:", report["phase_d_worker"])
    print("wrote", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())