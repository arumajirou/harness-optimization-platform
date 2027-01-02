"""Harbor/OpenCode integration with a run-scoped, fixed-model Docker relay."""

from __future__ import annotations

import json
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from optimizer_platform.contracts.benchmark import BenchmarkConfig
from optimizer_platform.integrations.benchmarks.catalog import BENCHMARKS
from optimizer_platform.integrations.benchmarks.chat import BenchmarkChat
from optimizer_platform.integrations.benchmarks.execution import atomic_json
from optimizer_platform.integrations.benchmarks.results import read_records


def _gateway() -> str:
    result = subprocess.run(
        [
            "docker",
            "network",
            "inspect",
            "bridge",
            "--format",
            "{{(index .IPAM.Config 0).Gateway}}",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    import ipaddress

    address = ipaddress.ip_address(result.stdout.strip())
    if not address.is_private or address.is_loopback:
        raise ValueError("Docker bridge must have a private non-loopback gateway")
    return str(address)


class ModelRelay(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, config: BenchmarkConfig, host: str):
        self.chat = BenchmarkChat(config)
        self.model = config.model
        super().__init__((host, 0), _RelayHandler)


class _RelayHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path != "/v1/models":
            self.send_error(404)
            return
        self._send(
            {"object": "list", "data": [{"id": self.server.model, "object": "model"}]}
        )

    def _send(self, payload: object):
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 < length <= 16 * 1024 * 1024:
            self.send_error(413)
            return
        try:
            payload = json.loads(self.rfile.read(length))
            if payload.get("model") != self.server.model:
                self.send_error(400, "only the pinned benchmark model is available")
                return
            streaming = bool(payload.get("stream"))
            response = self.server.chat.request(payload)
            if not streaming:
                self._send(response)
                return
            choice = response["choices"][0]
            message = dict(choice["message"])
            if message.get("tool_calls"):
                message["tool_calls"] = [
                    {"index": i, **call} for i, call in enumerate(message["tool_calls"])
                ]
            chunk = {
                "id": response.get("id", "benchmark"),
                "object": "chat.completion.chunk",
                "model": self.server.model,
                "choices": [{"index": 0, "delta": message, "finish_reason": None}],
            }
            finish = {
                **chunk,
                "choices": [
                    {
                        "index": 0,
                        "delta": {},
                        "finish_reason": choice.get("finish_reason", "stop"),
                    }
                ],
                "usage": response.get("usage"),
            }
            body = (
                "data: "
                + json.dumps(chunk)
                + "\n\ndata: "
                + json.dumps(finish)
                + "\n\ndata: [DONE]\n\n"
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception:
            self.send_error(502, "benchmark model request failed; not retried")


def harbor_config(config: BenchmarkConfig, base_url: str) -> dict:
    if not config.agent_version:
        raise ValueError("Harbor agent_version must be pinned")
    dataset = config.dataset_name
    if dataset is None:
        dataset = {
            "swe-bench-verified": "swe-bench/swe-bench-verified",
            "swe-bench-lite": "swe-bench/swe-bench-lite",
        }.get(config.suite, BENCHMARKS[config.suite].dataset)
    source = (
        {"path": str(Path(config.dataset).resolve())}
        if config.dataset and Path(config.dataset).is_dir()
        else {"name": dataset, "ref": config.revision}
    )
    source["task_names"] = list(config.task_ids)
    provider = {
        "npm": "@ai-sdk/openai-compatible",
        "options": {"baseURL": base_url, "apiKey": "EMPTY"},
        "models": {
            config.model: {
                "limit": {
                    "context": int(config.metadata.get("context_length", 196608)),
                    "output": config.max_output_tokens,
                },
                "options": {
                    "temperature": config.temperature,
                    **(
                        {"reasoningEffort": config.reasoning_effort}
                        if config.reasoning_effort
                        else {}
                    ),
                },
            }
        },
    }
    return {
        "job_name": config.run_id,
        "jobs_dir": str(config.run_dir / "jobs"),
        "n_concurrent_trials": 1,
        "n_attempts": 1,
        "retry": {"max_retries": 0},
        "environment": {"type": "docker", "delete": True},
        "agents": [
            {
                "name": config.agent,
                "version": config.agent_version,
                "model_name": "benchmark/" + config.model,
                "kwargs": {
                    "opencode_config": {
                        "provider": {"benchmark": provider},
                        "disabled_providers": ["opencode"],
                    }
                },
            }
        ],
        "datasets": [source],
    }


def run_harbor(config: BenchmarkConfig) -> None:
    if config.samples:
        data = read_records(Path(config.samples))
        atomic_json(config.run_dir / "native-results.json", data)
        return
    relay = ModelRelay(config, _gateway())
    thread = threading.Thread(target=relay.serve_forever, daemon=True)
    thread.start()
    path = config.run_dir / "harbor-job.json"
    atomic_json(
        path,
        harbor_config(
            config, f"http://{relay.server_address[0]}:{relay.server_port}/v1"
        ),
    )
    try:
        subprocess.run(
            [config.executable or "harbor", "run", "--config", str(path)], check=True
        )
    finally:
        relay.shutdown()
        relay.server_close()
        thread.join(timeout=3)
    trials = []
    for path in (config.run_dir / "jobs").rglob("result.json"):
        data = read_records(path)
        if not isinstance(data, dict) or "task_name" not in data:
            continue
        name = data["task_name"]
        if name not in config.task_ids and name.split("/")[-1] in config.task_ids:
            data["task_name"] = name.split("/")[-1]
        trials.append(data)
    if config.suite in {"swe-bench-verified", "swe-bench-lite"}:
        result = {"resolved_ids": [], "unresolved_ids": [], "error_ids": []}
        for trial in trials:
            reward = (
                (trial.get("verifier_result") or {}).get("rewards", {}).get("reward")
            )
            key = (
                "error_ids"
                if trial.get("exception_info") or reward is None
                else "resolved_ids"
                if reward == 1
                else "unresolved_ids"
            )
            result[key].append(trial["task_name"])
        atomic_json(config.run_dir / "native-results.json", result)
    else:
        atomic_json(config.run_dir / "native-results.json", {"trials": trials})
