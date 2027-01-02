import math

import pytest

from optimizer_platform.contracts.benchmark import BenchmarkConfig, TaskScore
from optimizer_platform.modules.benchmarks.domain import summarize
from optimizer_platform.integrations.benchmarks.catalog import BENCHMARKS


def config(**overrides):
    return BenchmarkConfig.from_mapping(
        {
            "suite": "longbench",
            "run_id": "test-1",
            "revision": "a" * 40,
            "model": "swift-local",
            "task_ids": ["sample-1"],
            "output_dir": "/tmp/benchmark-test",
            **overrides,
        }
    )


def test_catalog_covers_every_requested_suite():
    assert set(BENCHMARKS) == {
        "terminal-bench",
        "evalplus-humaneval",
        "evalplus-mbpp",
        "swe-bench-pro",
        "swe-bench-verified",
        "swe-bench-lite",
        "bfcl",
        "longbench",
        "longmemeval",
        "livecodebench",
        "lm-eval",
        "harness-surfaces",
    }


@pytest.mark.parametrize(
    "overrides",
    [
        {"revision": "latest"},
        {"task_ids": []},
        {"task_ids": ["*"]},
        {"task_ids": ["x", "x"]},
        {"run_id": "../escape"},
        {"timeout_seconds": 0},
        {"timeout_seconds": math.nan},
        {"max_output_tokens": True},
        {"endpoint": "https://external.invalid/v1"},
        {"api_key": "not-allowed"},
    ],
)
def test_invalid_or_unbounded_plan_is_rejected(overrides):
    with pytest.raises(ValueError):
        config(**overrides)


def test_missing_tasks_are_not_counted_as_passes():
    result = summarize(config(task_ids=["one", "two"]), [TaskScore("one", 1.0)])
    assert result.status == "INCONCLUSIVE"
    assert result.completed == 1
    assert result.expected == 2
    assert result.metrics["accuracy"] == 0.5
    assert "missing_tasks" in result.reasons


def test_failed_native_process_never_passes_even_with_score():
    result = summarize(config(), [TaskScore("sample-1", 1.0)], returncode=2)
    assert result.status == "ERROR"


def test_duplicate_unexpected_and_nonfinite_scores_are_rejected():
    for scores in (
        [TaskScore("wrong", 1.0)],
        [TaskScore("sample-1", 1.0), TaskScore("sample-1", 0.0)],
    ):
        with pytest.raises(ValueError):
            summarize(config(), scores)
    with pytest.raises(ValueError):
        TaskScore("sample-1", math.nan)


def test_complete_zero_accuracy_is_valid_measurement_not_execution_failure():
    result = summarize(config(), [TaskScore("sample-1", 0.0)])
    assert result.status == "COMPLETED"
    assert result.metrics["accuracy"] == 0.0
    assert result.cost_micro_usd is None
