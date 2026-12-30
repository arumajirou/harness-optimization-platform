"""Native benchmark entry points and dependency recipes, separate from evidence."""

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class BenchmarkDefinition:
    suite: str
    engine: str
    url: str
    dataset: str
    package: str | None = None
    source: str | None = None
    metric: str = "accuracy"
    source_revision: str | None = None

    def to_payload(self):
        return asdict(self)


BENCHMARKS = {
    d.suite: d
    for d in (
        BenchmarkDefinition(
            "terminal-bench",
            "harbor",
            "https://www.tbench.ai/",
            "terminal-bench/terminal-bench-2-1",
            "harbor==0.20.0",
        ),
        BenchmarkDefinition(
            "evalplus-humaneval",
            "evalplus",
            "https://github.com/evalplus/evalplus",
            "humaneval",
            "evalplus==0.3.1",
        ),
        BenchmarkDefinition(
            "evalplus-mbpp",
            "evalplus",
            "https://github.com/evalplus/evalplus",
            "mbpp",
            "evalplus==0.3.1",
        ),
        BenchmarkDefinition(
            "swe-bench-pro",
            "harbor",
            "https://github.com/scaleapi/SWE-bench_Pro-os",
            "swebench-pro",
            "harbor==0.20.0",
        ),
        BenchmarkDefinition(
            "swe-bench-verified",
            "swebench",
            "https://github.com/SWE-bench/SWE-bench",
            "princeton-nlp/SWE-bench_Verified",
            "swebench==5.0.2",
        ),
        BenchmarkDefinition(
            "swe-bench-lite",
            "swebench",
            "https://github.com/SWE-bench/SWE-bench",
            "princeton-nlp/SWE-bench_Lite",
            "swebench==5.0.2",
        ),
        BenchmarkDefinition(
            "bfcl",
            "bfcl",
            "https://gorilla.cs.berkeley.edu/leaderboard.html",
            "bfcl-v4",
            "bfcl-eval==2026.3.23",
        ),
        BenchmarkDefinition(
            "longbench",
            "longbench",
            "https://github.com/THUDM/LongBench",
            "THUDM/LongBench-v2",
            source="https://github.com/THUDM/LongBench.git",
            source_revision="2e00731f8d0bff23dc4325161044d0ed8af94c1e",
        ),
        BenchmarkDefinition(
            "longmemeval",
            "longmemeval",
            "https://github.com/xiaowu0162/LongMemEval",
            "xiaowu0162/longmemeval-cleaned",
            source="https://github.com/xiaowu0162/LongMemEval.git",
            source_revision="9e0b455f4ef0e2ab8f2e582289761153549043fc",
        ),
        BenchmarkDefinition(
            "livecodebench",
            "livecodebench",
            "https://github.com/LiveCodeBench/LiveCodeBench",
            "livecodebench/code_generation_lite",
            source="https://github.com/LiveCodeBench/LiveCodeBench.git",
            source_revision="28fef95ea8c9f7a547c8329f2cd3d32b92c1fa24",
        ),
        BenchmarkDefinition(
            "lm-eval",
            "lm_eval",
            "https://github.com/EleutherAI/lm-evaluation-harness",
            "explicit task selection",
            "lm_eval==0.4.12",
        ),
        BenchmarkDefinition(
            "harness-surfaces",
            "pytest",
            "https://github.com/arumajirou/harness-optimization-platform",
            "H01-H16",
            "pytest>=8",
        ),
    )
}
