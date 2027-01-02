import json

import pytest

from optimizer_platform.integrations.benchmarks.results import parse_results


@pytest.mark.parametrize(
    "suite,payload",
    [
        (
            "terminal-bench",
            {"task_name": "task", "verifier_result": {"rewards": {"reward": 1.0}}},
        ),
        (
            "swe-bench-pro",
            {"task_name": "task", "verifier_result": {"rewards": {"reward": 1.0}}},
        ),
        (
            "evalplus-humaneval",
            {"eval": {"task": [{"base_status": "pass", "plus_status": "pass"}]}},
        ),
        (
            "evalplus-mbpp",
            {"eval": {"task": [{"base_status": "pass", "plus_status": "pass"}]}},
        ),
        ("swe-bench-verified", {"resolved_ids": ["task"], "unresolved_ids": []}),
        ("swe-bench-lite", {"resolved_ids": ["task"], "unresolved_ids": []}),
        ("bfcl", [{"id": "task", "valid": True}]),
        ("longbench", [{"_id": "task", "judge": True}]),
        ("longmemeval", [{"question_id": "task", "autoeval_label": {"label": True}}]),
        ("livecodebench", [{"question_id": "task", "graded_list": [True]}]),
        ("lm-eval", {"results": {"task": {"acc,none": 1.0}}}),
        ("harness-surfaces", {"rows": [{"surface_id": "task", "decision": "ADOPT"}]}),
    ],
)
def test_native_formats_produce_task_scores(tmp_path, suite, payload):
    path = tmp_path / "native.json"
    path.write_text(json.dumps(payload))
    scores = parse_results(suite, path)
    assert len(scores) == 1
    assert scores[0].task_id == "task"
    assert scores[0].score == 1.0


def test_harbor_exception_is_not_a_success(tmp_path):
    p = tmp_path / "result.json"
    p.write_text(
        json.dumps(
            {
                "task_name": "task",
                "exception_info": {"exception_type": "Timeout"},
                "verifier_result": {"rewards": {"reward": 1}},
            }
        )
    )
    assert parse_results("terminal-bench", p)[0].score is None


def test_evalplus_requires_extended_tests_not_only_base(tmp_path):
    p = tmp_path / "result.json"
    p.write_text(
        json.dumps({"eval": {"task": [{"base_status": "pass", "plus_status": "fail"}]}})
    )
    assert parse_results("evalplus-humaneval", p)[0].score == 0.0


def test_missing_judgment_stays_unknown(tmp_path):
    p = tmp_path / "result.json"
    p.write_text(json.dumps([{"question_id": "task", "hypothesis": "yes"}]))
    assert parse_results("longmemeval", p)[0].score is None


def test_lm_eval_does_not_guess_which_metric_to_use(tmp_path):
    p = tmp_path / "result.json"
    p.write_text(
        json.dumps({"results": {"task": {"acc,none": 1.0, "exact_match,none": 0.0}}})
    )
    with pytest.raises(ValueError, match="metric"):
        parse_results("lm-eval", p)
    assert parse_results("lm-eval", p, metric="exact_match,none")[0].score == 0.0
