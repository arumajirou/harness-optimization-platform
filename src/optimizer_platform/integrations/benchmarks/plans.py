"""Concrete native command plans. Nothing is dispatched by planning."""

from __future__ import annotations

import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

from optimizer_platform.contracts.benchmark import BenchmarkConfig
from optimizer_platform.integrations.benchmarks.catalog import BENCHMARKS
from optimizer_platform.integrations.benchmarks.execution import CommandStep


@dataclass(frozen=True)
class BenchmarkPlan:
    steps: list[CommandStep]
    result_path: str
    files: dict[str, object] = field(default_factory=dict)

    def to_payload(self):
        return asdict(self)


def build_plan(config: BenchmarkConfig) -> BenchmarkPlan:
    config.validate()
    if config.suite not in BENCHMARKS:
        raise ValueError(f"unknown benchmark: {config.suite}")
    engine = BENCHMARKS[config.suite].engine
    if engine != "pytest" and config.samples is None and not config.allow_model_calls:
        raise ValueError(
            "generation requires allow_model_calls=true; supply samples for evaluation-only"
        )
    native_python = config.native_python or sys.executable
    project_src = str(Path(__file__).resolve().parents[3])
    env = {
        "PYTHONPATH": project_src,
        "OPENAI_BASE_URL": config.endpoint,
        "OPENAI_API_KEY": "EMPTY",
        "TOKENIZERS_PARALLELISM": "false",
    }
    config_path = str(config.run_dir / "config.json")
    argv = (
        native_python,
        "-m",
        "optimizer_platform.integrations.benchmarks.native",
        "--config",
        config_path,
    )
    # The bridge uses official evaluators and their original result formats.
    # Dataset answers are never sent to a generation endpoint.
    if engine in {"longbench", "longmemeval", "livecodebench"} and not config.dataset:
        raise ValueError(f"{config.suite} requires a prepared local dataset")
    if (
        engine in {"longbench", "longmemeval", "livecodebench"}
        and not config.source_dir
    ):
        raise ValueError(f"{config.suite} requires a pinned upstream source_dir")
    if engine == "longmemeval" and not config.samples and not config.judge_model:
        raise ValueError("LongMemEval requires an explicit judge_model")
    if engine == "swebench" and not config.dataset:
        raise ValueError("SWE-bench requires a prepared revision-pinned local dataset")
    if engine == "lm_eval" and not config.metric:
        raise ValueError("lm-eval requires an explicit metric")
    return BenchmarkPlan(
        [CommandStep(engine, argv, env)], str(config.run_dir / "native-results.json")
    )
