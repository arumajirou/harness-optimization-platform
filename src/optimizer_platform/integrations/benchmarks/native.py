"""Native suite bridges, run in their isolated upstream dependency environment."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from optimizer_platform.contracts.benchmark import BenchmarkConfig
from optimizer_platform.integrations.benchmarks.catalog import BENCHMARKS
from optimizer_platform.integrations.benchmarks.chat import (
    BenchmarkChat,
    extract_code,
    load_selected,
)
from optimizer_platform.integrations.benchmarks.execution import atomic_json
from optimizer_platform.integrations.benchmarks.results import (
    parse_results,
    read_records,
)
from optimizer_platform.integrations.benchmarks.text_tasks import longbench, longmemeval


def _run(argv: list[str], *, env: dict[str, str] | None = None) -> None:
    subprocess.run(argv, check=True, env={**os.environ, **(env or {})})


def _docker(
    config: BenchmarkConfig, command: list[str], *, source: str | None = None
) -> None:
    root = config.run_dir
    name = "benchmark-" + config.run_id.lower()
    argv = [
        "docker",
        "run",
        "--rm",
        "--name",
        name,
        "--network",
        "none",
        "--cpus",
        "2",
        "--memory",
        "2g",
        "--pids-limit",
        "256",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--read-only",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,size=512m",
        "--mount",
        f"type=bind,src={root},dst=/work",
        "--workdir",
        "/work",
        "--env",
        "PYTHONDONTWRITEBYTECODE=1",
        "--env",
        "XDG_CACHE_HOME=/work/cache",
        "--env",
        "HOME=/tmp",
    ]
    if source:
        project_src = Path(__file__).resolve().parents[3]
        argv.extend(
            [
                "--mount",
                f"type=bind,src={project_src},dst=/platform,readonly",
                "--mount",
                f"type=bind,src={Path(source).resolve()},dst=/upstream,readonly",
                "--env",
                "PYTHONPATH=/platform:/upstream",
            ]
        )
    argv.extend(
        [
            str(config.metadata.get("evaluator_image", "ganler/evalplus:v0.3.1")),
            *command,
        ]
    )
    try:
        _run(argv)
    finally:
        # docker client termination alone does not stop a container. Only the
        # container with this run's unique name is ever stopped.
        subprocess.run(
            ["docker", "rm", "--force", name],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )


def evalplus(config: BenchmarkConfig) -> None:
    samples = config.run_dir / "samples.jsonl"
    if config.samples:
        rows = read_records(Path(config.samples))
        selected = [r for r in rows if str(r["task_id"]) in config.task_ids]
        if len(selected) != len(config.task_ids):
            raise ValueError(
                "EvalPlus requires one sample per explicitly selected task"
            )
    else:
        rows = load_selected(config, id_key="task_id")
        chat = BenchmarkChat(config)
        selected = [
            {
                "task_id": str(row["task_id"]),
                "solution": extract_code(
                    chat.complete(
                        "Complete this Python programming task. Return the complete Python solution in a code block.\n\n"
                        + row["prompt"]
                    ),
                    row["prompt"],
                ),
            }
            for row in rows
        ]
    samples.write_text("".join(json.dumps(row) + "\n" for row in selected))
    dataset = BENCHMARKS[config.suite].dataset
    # Cache preparation is explicit and separate from isolated code execution.
    dataset_path = config.metadata.get("evalplus_data")
    if not dataset_path:
        raise ValueError(
            "metadata.evalplus_data must point to the prepared official extended-test dataset"
        )
    shutil.copyfile(str(dataset_path), config.run_dir / "official-dataset.jsonl")
    override = (
        "HUMANEVAL_OVERRIDE_PATH" if dataset == "humaneval" else "MBPP_OVERRIDE_PATH"
    )
    _docker(
        config,
        [
            "env",
            f"{override}=/work/official-dataset.jsonl",
            "evalplus.evaluate",
            "--dataset",
            dataset,
            "--samples",
            "/work/samples.jsonl",
            "--parallel",
            "1",
        ],
    )
    results = list(config.run_dir.glob("*eval_results.json"))
    if len(results) != 1:
        raise ValueError("EvalPlus did not produce exactly one native result artifact")
    shutil.copyfile(results[0], config.run_dir / "native-results.json")


def livecodebench(config: BenchmarkConfig) -> None:
    rows = load_selected(config, id_key="question_id")
    atomic_json(config.run_dir / "selected-dataset.json", rows)
    if config.samples:
        generated = [
            r
            for r in read_records(Path(config.samples))
            if str(r["question_id"]) in config.task_ids
        ]
    else:
        chat = BenchmarkChat(config)
        generated = []
        for row in rows:
            prompt = (
                "Solve the following programming problem in Python. Return only the complete solution in a Python code block.\n\n"
                + row["question_content"]
                + "\n\n"
                + (row.get("starter_code") or "")
            )
            generated.append(
                {
                    "question_id": str(row["question_id"]),
                    "code_list": [extract_code(chat.complete(prompt))],
                }
            )
    atomic_json(config.run_dir / "samples.json", generated)
    _docker(
        config,
        [
            "python",
            "-m",
            "optimizer_platform.integrations.benchmarks.codegen_worker",
            "--dataset",
            "/work/selected-dataset.json",
            "--samples",
            "/work/samples.json",
            "--output",
            "/work/native-results.json",
            "--source",
            "/upstream",
        ],
        source=config.source_dir,
    )


def swebench(config: BenchmarkConfig) -> None:
    if config.samples is None:
        # Harbor's independently maintained SWE-bench adapter provides the
        # end-to-end agent path; native swebench remains available for patches.
        harbor(config)
        return
    predictions = [
        r
        for r in read_records(Path(config.samples))
        if str(r["instance_id"]) in config.task_ids
    ]
    if len(predictions) != len(config.task_ids):
        raise ValueError("SWE-bench requires predictions for every selected instance")
    path = config.run_dir / "predictions.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in predictions))
    argv = [
        str(config.executable or Path(sys.executable).parent / "swebench"),
        "eval",
        str(config.dataset),
        "--predictions",
        str(path),
        "--run-id",
        config.run_id,
        "--workers",
        "1",
        "--report-dir",
        str(config.run_dir / "reports"),
        "--timeout",
        str(int(config.request_timeout_seconds)),
    ]
    for task in config.task_ids:
        argv.extend(["--instance", task])
    _run(argv)
    reports = list((config.run_dir / "reports").glob("*.json"))
    native = [
        p
        for p in reports
        if isinstance(read_records(p), dict) and "resolved_ids" in read_records(p)
    ]
    if len(native) != 1:
        raise ValueError("SWE-bench did not emit a single selected-instance report")
    shutil.copyfile(native[0], config.run_dir / "native-results.json")


def lm_eval(config: BenchmarkConfig) -> None:
    if config.samples:
        shutil.copyfile(config.samples, config.run_dir / "native-results.json")
        return
    argv = [
        str(config.executable or Path(sys.executable).parent / "lm_eval"),
        "--model",
        "local-chat-completions",
        "--model_args",
        f"model={config.model},base_url={config.endpoint.rstrip('/')}/chat/completions,num_concurrent=1,max_retries=0,tokenized_requests=False",
        "--tasks",
        ",".join(config.task_ids),
        "--batch_size",
        "1",
        "--apply_chat_template",
        "--output_path",
        str(config.run_dir / "lm-results"),
        "--gen_kwargs",
        f"max_gen_toks={config.max_output_tokens},temperature={config.temperature}",
    ]
    if config.metadata.get("limit") is not None:
        argv.extend(["--limit", str(config.metadata["limit"])])
    _run(argv)
    files = list((config.run_dir / "lm-results").rglob("results*.json"))
    if len(files) != 1:
        raise ValueError("lm-eval did not produce exactly one results artifact")
    shutil.copyfile(files[0], config.run_dir / "native-results.json")


def harness_surfaces(config: BenchmarkConfig) -> None:
    from dataclasses import asdict
    from optimizer_platform.integrations.evaluators.independent import (
        IndependentVerifier,
    )
    from optimizer_platform.integrations.sandboxes.local_harness import (
        LocalHarnessExecutor,
    )
    from optimizer_platform.modules.optimization.surface_matrix import (
        ALL_COMMANDS,
        FIXED_TASK,
        SCORE_COMMAND,
        VERIFIER_REF,
        build_matrix,
    )

    executor = LocalHarnessExecutor(
        config.run_dir / "workspaces",
        allowed_commands=ALL_COMMANDS,
        timeout_seconds=30,
        local_compute_rate_micro_usd_per_second=1000,
    )
    verifier = IndependentVerifier(
        verifiers={VERIFIER_REF: SCORE_COMMAND},
        task_registry={(FIXED_TASK["task_id"], FIXED_TASK["revision"]): {}},
        workspace_root=config.run_dir / "workspaces",
        timeout_seconds=10,
    )
    rows = build_matrix(
        executor,
        lambda workspace, ref: verifier._verify({"workspace": workspace}, ref),
        task=FIXED_TASK,
        baseline_config={"workspace_profile": "local"},
    )
    atomic_json(
        config.run_dir / "native-results.json",
        {"rows": [asdict(r) for r in rows if r.surface_id in config.task_ids]},
    )


def harbor(config: BenchmarkConfig) -> None:
    from optimizer_platform.integrations.benchmarks.harbor_bridge import run_harbor

    run_harbor(config)


def bfcl(config: BenchmarkConfig) -> None:
    from optimizer_platform.integrations.benchmarks.bfcl_bridge import run_bfcl

    run_bfcl(config)


RUNNERS = {
    "evalplus": evalplus,
    "livecodebench": livecodebench,
    "longbench": longbench,
    "longmemeval": longmemeval,
    "swebench": swebench,
    "lm_eval": lm_eval,
    "pytest": harness_surfaces,
    "harbor": harbor,
    "bfcl": bfcl,
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    config = BenchmarkConfig.from_mapping(json.loads(args.config.read_text()))
    config.run_dir.mkdir(parents=True, exist_ok=True)
    try:
        RUNNERS[BENCHMARKS[config.suite].engine](config)
        parse_results(
            config.suite, config.run_dir / "native-results.json", metric=config.metric
        )
    except Exception as exc:
        atomic_json(
            config.run_dir / "native-error.json",
            {"type": type(exc).__name__, "error": str(exc)},
        )
        raise
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
