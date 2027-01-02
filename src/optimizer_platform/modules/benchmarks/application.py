"""Benchmark orchestration; native scores do not grant deployment authority."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from optimizer_platform.contracts.benchmark import BenchmarkConfig, BenchmarkResult
from optimizer_platform.integrations.benchmarks.execution import (
    atomic_json,
    execute_steps,
)
from optimizer_platform.integrations.benchmarks.plans import build_plan
from optimizer_platform.integrations.benchmarks.results import parse_results
from optimizer_platform.modules.benchmarks.domain import summarize


def load_config(path: Path) -> BenchmarkConfig:
    return BenchmarkConfig.from_mapping(json.loads(path.read_text()))


def import_results(config: BenchmarkConfig, path: Path) -> BenchmarkResult:
    scores = parse_results(config.suite, path, metric=config.metric)
    result = summarize(config, scores)
    atomic_json(config.run_dir / "imported-result.json", result.to_payload())
    return result


def run_benchmark(config: BenchmarkConfig) -> BenchmarkResult:
    plan = build_plan(config)
    config.run_dir.mkdir(parents=True, exist_ok=True)
    atomic_json(config.run_dir / "plan.json", plan.to_payload())
    outcome = execute_steps(config, plan.steps)
    path = Path(plan.result_path)
    scores = []
    parse_error = None
    if path.exists():
        try:
            scores = parse_results(config.suite, path, metric=config.metric)
        except (ValueError, KeyError, TypeError) as exc:
            parse_error = str(exc)
    result = summarize(
        config,
        scores,
        returncode=outcome.returncode or (2 if parse_error else 0),
        timed_out=outcome.timed_out,
        elapsed_seconds=outcome.elapsed_seconds,
    )
    if parse_error:
        result = replace(result, reasons=result.reasons + ("invalid_native_result",))
        atomic_json(config.run_dir / "parse-error.json", {"error": parse_error})
    atomic_json(config.run_dir / "report.json", result.to_payload())
    return result
