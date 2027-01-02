"""Official code evaluators; invoked inside the bounded Docker evaluator."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def livecodebench(dataset: str, samples: str, output: str, source: str) -> None:
    sys.path.insert(0, source)
    from lcb_runner.benchmarks.code_generation import CodeGenerationProblem
    from lcb_runner.evaluation.compute_code_generation_metrics import codegen_metrics

    raw = json.loads(Path(dataset).read_text())
    generated = {
        str(r["question_id"]): r["code_list"]
        for r in json.loads(Path(samples).read_text())
    }
    selected = [
        CodeGenerationProblem(**r) for r in raw if str(r["question_id"]) in generated
    ]
    if len(selected) != len(generated):
        raise ValueError("prediction IDs do not match selected dataset")
    metric_samples = [p.get_evaluation_sample() for p in selected]
    code = [generated[str(p.question_id)] for p in selected]
    metrics = codegen_metrics(
        metric_samples, code, k_list=[1], num_process_evaluate=1, timeout=6
    )
    rows = []
    for index, problem in enumerate(selected):
        outcomes = metrics[1].get(index, metrics[1].get(str(index)))
        if outcomes is None:
            raise ValueError("native evaluator did not return every selected problem")
        graded = [
            bool(tests) and all(value is True for value in tests) for tests in outcomes
        ]
        rows.append({"question_id": str(problem.question_id), "graded_list": graded})
    Path(output).write_text(json.dumps(rows))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--samples", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--source", required=True)
    args = parser.parse_args()
    livecodebench(args.dataset, args.samples, args.output, args.source)


if __name__ == "__main__":
    main()
