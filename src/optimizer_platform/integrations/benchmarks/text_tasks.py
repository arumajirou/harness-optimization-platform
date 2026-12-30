"""LongBench and LongMemEval bridges retaining upstream prompts and judgments."""

from __future__ import annotations

import importlib.util
from pathlib import Path

from optimizer_platform.contracts.benchmark import BenchmarkConfig
from optimizer_platform.integrations.benchmarks.chat import BenchmarkChat, load_selected
from optimizer_platform.integrations.benchmarks.execution import atomic_json
from optimizer_platform.integrations.benchmarks.results import read_records


def load_upstream_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ValueError(f"cannot import pinned upstream module: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def longbench(config: BenchmarkConfig) -> None:
    rows = load_selected(config, id_key="_id")
    upstream = Path(config.source_dir or "")
    # Import only the lightweight answer extractor by parsing its AST: pred.py's
    # module-level GPU/tokenizer imports are unrelated to scoring this API run.
    import ast
    import re

    tree = ast.parse((upstream / "pred.py").read_text())
    extractor = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "extract_answer"
    )
    namespace = {"re": re}
    exec(
        compile(
            ast.Module(body=[extractor], type_ignores=[]),
            str(upstream / "pred.py"),
            "exec",
        ),
        namespace,
    )
    template = Path(
        config.prompt_template or upstream / "prompts/0shot.txt"
    ).read_text()
    samples = {}
    if config.samples:
        samples = {str(r["_id"]): r for r in read_records(Path(config.samples))}
    chat = BenchmarkChat(config) if not config.samples else None
    results = []
    for row in rows:
        task_id = str(row["_id"])
        prompt = template
        for token, key in {
            "$DOC$": "context",
            "$Q$": "question",
            "$C_A$": "choice_A",
            "$C_B$": "choice_B",
            "$C_C$": "choice_C",
            "$C_D$": "choice_D",
        }.items():
            prompt = prompt.replace(token, str(row[key]).strip())
        if config.samples:
            response = samples[task_id]["response"]
        else:
            assert chat is not None
            response = chat.complete(prompt)
        prediction = namespace["extract_answer"](response)
        results.append(
            {
                "_id": task_id,
                "response": response,
                "pred": prediction,
                "judge": prediction == row["answer"],
            }
        )
        atomic_json(config.run_dir / "native-results.json", results)


def longmemeval(config: BenchmarkConfig) -> None:
    rows = load_selected(config, id_key="question_id")
    upstream = Path(config.source_dir or "")
    module = load_upstream_module(
        upstream / "src/evaluation/evaluate_qa.py", "_longmemeval_native"
    )
    samples = (
        {str(r["question_id"]): r for r in read_records(Path(config.samples))}
        if config.samples
        else {}
    )
    chat = BenchmarkChat(config) if config.allow_model_calls else None
    results = []
    for row in rows:
        task_id = str(row["question_id"])
        sample = samples.get(task_id)
        if sample is not None and isinstance(
            (sample.get("autoeval_label") or {}).get("label"), bool
        ):
            results.append(sample)
            continue
        if chat is None:
            raise ValueError(
                "LongMemEval generation/judgment requires allow_model_calls"
            )
        if sample is None:
            history = []
            dates = row.get("haystack_dates", [])
            for index, session in enumerate(row["haystack_sessions"]):
                date = dates[index] if index < len(dates) else str(index)
                turns = "\n".join(
                    f"{turn['role']}: {turn['content']}" for turn in session
                )
                history.append(f"Session {date}\n{turns}")
            prompt = (
                "Use the conversation history to answer the question.\n\n"
                + "\n\n".join(history)
                + f"\n\nQuestion date: {row.get('question_date', '')}\nQuestion: {row['question']}"
            )
            hypothesis = chat.complete(prompt)
        else:
            hypothesis = sample["hypothesis"]
        judge_prompt = module.get_anscheck_prompt(
            row["question_type"],
            row["question"],
            row["answer"],
            hypothesis,
            abstention="_abs" in task_id,
        )
        judgment = chat.complete(judge_prompt, judge=True).strip().lower()
        if judgment not in {"yes", "no"}:
            raise ValueError("judge returned no unambiguous yes/no verdict")
        results.append(
            {
                "question_id": task_id,
                "hypothesis": hypothesis,
                "autoeval_label": {
                    "model": config.judge_model,
                    "label": judgment == "yes",
                },
            }
        )
        atomic_json(config.run_dir / "native-results.json", results)
    atomic_json(config.run_dir / "native-results.json", results)
