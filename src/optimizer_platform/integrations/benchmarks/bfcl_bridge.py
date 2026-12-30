"""Register a bounded local client in BFCL; retain BFCL generation and checkers."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from types import SimpleNamespace

from optimizer_platform.contracts.benchmark import BenchmarkConfig
from optimizer_platform.integrations.benchmarks.execution import atomic_json
from optimizer_platform.integrations.benchmarks.results import read_records


def run_bfcl(config: BenchmarkConfig) -> None:
    project = config.run_dir / "bfcl"
    project.mkdir(parents=True, exist_ok=True)
    os.environ["BFCL_PROJECT_ROOT"] = str(project)
    from bfcl_eval.constants.model_config import MODEL_CONFIG_MAPPING, ModelConfig
    from bfcl_eval.model_handler.api_inference.openai_completion import (
        OpenAICompletionsHandler,
    )
    from openai import OpenAI

    alias = "benchmark-local-FC"

    class LocalHandler(OpenAICompletionsHandler):
        def _build_client_kwargs(self):
            return {
                "base_url": config.endpoint,
                "api_key": "EMPTY",
                "max_retries": 0,
                "timeout": config.request_timeout_seconds,
            }

        def generate_with_backoff(self, **kwargs):
            import time

            kwargs["max_tokens"] = config.max_output_tokens
            kwargs.pop("store", None)
            if config.reasoning_effort:
                kwargs["extra_body"] = {"reasoning_effort": config.reasoning_effort}
            started = time.monotonic()
            response = self.client.chat.completions.create(**kwargs)
            record = {
                "model": config.model,
                "role": "target",
                "request_id": response.id,
                "usage": response.usage.model_dump() if response.usage else None,
                "elapsed_seconds": time.monotonic() - started,
                "cost_micro_usd": None,
            }
            with (config.run_dir / "model-calls.jsonl").open("a") as file:
                file.write(json.dumps(record) + "\n")
            return response, record["elapsed_seconds"]

    MODEL_CONFIG_MAPPING[alias] = ModelConfig(
        model_name=config.model,
        display_name=config.model,
        url="http://localhost",
        org="local",
        license="model-license",
        model_handler=LocalHandler,
        is_fc_model=True,
    )
    # Force client validation now, before task dispatch.
    client = OpenAI(base_url=config.endpoint, api_key="EMPTY", max_retries=0)
    client.close()
    categories = sorted({task.rsplit("_", 1)[0] for task in config.task_ids})
    if config.category:
        categories = [config.category]
    ids = {
        category: [task for task in config.task_ids if task.startswith(category + "_")]
        for category in categories
    }
    if sum(map(len, ids.values())) != len(config.task_ids):
        raise ValueError("BFCL category does not match selected task IDs")
    atomic_json(project / "test_case_ids_to_generate.json", ids)
    from bfcl_eval._llm_response_generation import main as generate
    from bfcl_eval.eval_checker.eval_runner import main as evaluate

    result_dir = project / "result"
    score_dir = project / "score"
    if config.samples:
        source = Path(config.samples)
        if not source.is_dir():
            raise ValueError("BFCL samples must be a native result directory")
        shutil.copytree(source, result_dir, dirs_exist_ok=True)
    else:
        generate(
            SimpleNamespace(
                model=[alias],
                test_category=categories,
                temperature=config.temperature,
                include_input_log=False,
                exclude_state_log=True,
                num_gpus=0,
                num_threads=1,
                gpu_memory_utilization=0.0,
                backend="sglang",
                skip_server_setup=True,
                local_model_path=None,
                result_dir=str(result_dir),
                allow_overwrite=False,
                run_ids=True,
                enable_lora=False,
                max_lora_rank=None,
                lora_modules=None,
            )
        )
    evaluate([alias], categories, str(result_dir), str(score_dir), partial_eval=True)
    rows = []
    for path in score_dir.rglob("*.json"):
        data = read_records(path)
        records = data if isinstance(data, list) else [data]
        rows.extend(
            row
            for row in records
            if isinstance(row, dict)
            and str(row.get("id")) in config.task_ids
            and isinstance(row.get("valid"), bool)
        )
    atomic_json(config.run_dir / "native-results.json", rows)
