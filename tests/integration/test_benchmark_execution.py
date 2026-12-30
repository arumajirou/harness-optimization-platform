import json
import sys

import pytest

from optimizer_platform.contracts.benchmark import BenchmarkConfig
from optimizer_platform.integrations.benchmarks.execution import (
    CommandStep,
    execute_steps,
)
from optimizer_platform.integrations.benchmarks.plans import build_plan


def conf(tmp_path, **kwargs):
    return BenchmarkConfig.from_mapping(
        {
            "suite": "longbench",
            "run_id": "bounded",
            "revision": "a" * 40,
            "model": "swift",
            "task_ids": ["q1"],
            "output_dir": str(tmp_path),
            **kwargs,
        }
    )


def test_bounded_command_captures_native_evidence_and_exit(tmp_path):
    c = conf(tmp_path)
    steps = [
        CommandStep(
            "score",
            (
                sys.executable,
                "-c",
                "from pathlib import Path; Path('native.json').write_text('[]')",
            ),
        )
    ]
    result = execute_steps(c, steps)
    assert result.returncode == 0
    assert (c.run_dir / "native.json").read_text() == "[]"
    state = json.loads((c.run_dir / "process-state.json").read_text())
    assert state["status"] == "COMPLETED"


def test_native_failure_stops_later_commands(tmp_path):
    c = conf(tmp_path)
    result = execute_steps(
        c,
        [
            CommandStep("fail", (sys.executable, "-c", "raise SystemExit(7)")),
            CommandStep(
                "must-not-run", (sys.executable, "-c", "open('wrong','w').close()")
            ),
        ],
    )
    assert result.returncode == 7
    assert not (c.run_dir / "wrong").exists()


def test_timeout_kills_owned_process_and_leaves_checkpoint(tmp_path):
    c = conf(tmp_path, timeout_seconds=0.15)
    result = execute_steps(
        c, [CommandStep("slow", (sys.executable, "-c", "import time; time.sleep(10)"))]
    )
    assert result.timed_out
    assert (
        json.loads((c.run_dir / "process-state.json").read_text())["status"]
        == "TIMED_OUT"
    )


def test_completed_run_is_not_dispatched_again(tmp_path):
    c = conf(tmp_path)
    step = CommandStep("once", (sys.executable, "-c", "open('count','a').write('x')"))
    execute_steps(c, [step])
    execute_steps(c, [step])
    assert (c.run_dir / "count").read_text() == "x"


def test_changed_plan_cannot_reuse_old_run(tmp_path):
    c = conf(tmp_path)
    execute_steps(c, [CommandStep("one", (sys.executable, "-c", "pass"))])
    with pytest.raises(ValueError, match="changed"):
        execute_steps(c, [CommandStep("two", (sys.executable, "-c", "pass"))])


@pytest.mark.parametrize(
    "suite",
    [
        "terminal-bench",
        "swe-bench-pro",
        "evalplus-humaneval",
        "evalplus-mbpp",
        "swe-bench-verified",
        "swe-bench-lite",
        "bfcl",
        "longbench",
        "longmemeval",
        "livecodebench",
        "lm-eval",
        "harness-surfaces",
    ],
)
def test_all_suites_have_concrete_native_run_plan(tmp_path, suite):
    dataset = tmp_path / "dataset.json"
    dataset.write_text("[]")
    c = conf(
        tmp_path,
        suite=suite,
        dataset=str(dataset),
        samples=str(dataset),
        source_dir=str(tmp_path),
        judge_model="judge",
        prompt_template=str(dataset),
        metric="acc,none",
        agent_version="1.0.0",
        category="simple_python",
        native_python=sys.executable,
    )
    plan = build_plan(c)
    assert plan.steps
    assert all(
        step.argv and all(isinstance(a, str) for a in step.argv) for step in plan.steps
    )
    assert plan.result_path
    assert all("shell=True" not in str(step) for step in plan.steps)


def test_plans_require_live_opt_in_for_generation(tmp_path):
    with pytest.raises(ValueError, match="allow_model_calls"):
        build_plan(conf(tmp_path, dataset=str(tmp_path / "data.json")))
