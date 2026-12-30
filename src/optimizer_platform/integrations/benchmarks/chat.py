"""Loopback-only chat transport for benchmark generation, with no automatic retry."""

from __future__ import annotations

import json
import time
import urllib.request
from pathlib import Path
from typing import Any

from optimizer_platform.contracts.benchmark import BenchmarkConfig


class BenchmarkChat:
    def __init__(self, config: BenchmarkConfig):
        config.validate()
        if not config.allow_model_calls:
            raise ValueError("allow_model_calls is required")
        self.config = config
        self.deadline = time.monotonic() + config.timeout_seconds

    def complete(self, prompt: str, *, judge: bool = False) -> str:
        messages = [{"role": "user", "content": prompt}]
        response = self.request({"messages": messages}, judge=judge)
        message = response["choices"][0]["message"]
        content = message.get("content")
        if not isinstance(content, str):
            raise ValueError("model returned non-text content")
        if response["choices"][0].get("finish_reason") == "length":
            raise ValueError("model output reached its token limit")
        return content

    def request(
        self, payload: dict[str, Any], *, judge: bool = False
    ) -> dict[str, Any]:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("benchmark deadline exceeded")
        c = self.config
        endpoint = (c.judge_endpoint or c.endpoint) if judge else c.endpoint
        model = c.judge_model if judge else c.model
        if not model:
            raise ValueError("an explicit judge_model is required")
        payload = {
            **payload,
            "model": model,
            "max_tokens": min(c.max_output_tokens, 16)
            if judge
            else c.max_output_tokens,
            "temperature": 0.0 if judge else c.temperature,
            "stream": False,
        }
        if c.reasoning_effort and not judge:
            payload["reasoning_effort"] = c.reasoning_effort
        request = urllib.request.Request(
            endpoint.rstrip("/") + "/chat/completions",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        started = time.monotonic()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(
            request, timeout=min(c.request_timeout_seconds, remaining)
        ) as response:
            body = response.read(32 * 1024 * 1024 + 1)
            if len(body) > 32 * 1024 * 1024:
                raise ValueError("model response exceeds the benchmark response cap")
            result = json.loads(body)
        c.run_dir.mkdir(parents=True, exist_ok=True)
        record = {
            "model": model,
            "role": "judge" if judge else "target",
            "request_id": result.get("id"),
            "usage": result.get("usage"),
            "elapsed_seconds": time.monotonic() - started,
            "cost_micro_usd": result.get("cost_micro_usd"),
        }
        with (c.run_dir / "model-calls.jsonl").open("a") as log:
            log.write(json.dumps(record) + "\n")
        return result


def extract_code(text: str, prompt: str = "") -> str:
    import re

    matches = re.findall(r"```(?:python|py)?\s*\n(.*?)```", text, re.DOTALL)
    code = matches[-1] if matches else text
    if code.startswith(("    ", "\t")) and prompt:
        code = prompt + code
    return code.strip("\n") + "\n"


def load_selected(config: BenchmarkConfig, *, id_key: str) -> list[dict[str, Any]]:
    from optimizer_platform.integrations.benchmarks.results import read_records

    if not config.dataset:
        raise ValueError("prepared local dataset is required")
    raw = read_records(Path(config.dataset))
    rows = list(raw.values()) if isinstance(raw, dict) else raw
    if not isinstance(rows, list):
        raise ValueError("dataset must contain task records")
    lookup = {}
    for row in rows:
        key = str(row[id_key])
        if key in lookup:
            raise ValueError(f"duplicate dataset task {key}")
        lookup[key] = row
    missing = set(config.task_ids) - set(lookup)
    if missing:
        raise ValueError(f"selected tasks missing from dataset: {sorted(missing)}")
    return [lookup[t] for t in config.task_ids]
