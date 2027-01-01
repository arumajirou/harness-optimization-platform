"""UATEP v1.2 T-V12-06: CPU-only router dispatch latency benchmark.

Fixed inputs: 200 stub bins in one PATH dir, 1000 route() calls per category
set; reports median/p95/p99 wall latency per call. No GPU, no network.
"""
from __future__ import annotations

import statistics
import stat
import tempfile
import time
from pathlib import Path

from optimizer_platform.modules.tool_enforcement.registry import ToolProber
from optimizer_platform.modules.tool_enforcement.router import CommandRouter, RouterPolicy


def build_env(root: Path) -> tuple[CommandRouter, int]:
    d = root / "bin"
    d.mkdir(parents=True, exist_ok=True)
    n = 0
    for i in range(200):
        p = d / f"tool{i:03d}"
        p.write_text("#!/bin/sh\ntrue\n")
        p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        n += 1
    categories = {
        f"cat{i}": {"preferred": [f"tool{i:03d}", "missing_tool"], "fallback": [], "denied": []}
        for i in range(20)
    }
    policy = RouterPolicy(version="bench-1", categories=categories)
    return CommandRouter(policy, ToolProber(path_dirs=(str(d),))), n


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        router, n = build_env(Path(td))
        samples: list[float] = []
        for _ in range(5):  # warmup
            router.route("cat0")
        for i in range(1000):
            cat = f"cat{i % 20}"
            t0 = time.perf_counter()
            router.route(cat)
            samples.append((time.perf_counter() - t0) * 1000.0)
        samples.sort()
        print(json_out := {
            "bins": n,
            "calls": len(samples),
            "p50_ms": round(statistics.median(samples), 4),
            "p95_ms": round(samples[int(len(samples) * 0.95)], 4),
            "p99_ms": round(samples[int(len(samples) * 0.99)], 4),
            "mean_ms": round(statistics.fmean(samples), 4),
        })
    return 0


if __name__ == "__main__":
    raise SystemExit(main())