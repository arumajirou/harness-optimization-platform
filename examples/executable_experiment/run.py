#!/usr/bin/env python3
"""Reproducible executable CLI example with a loopback mock model server.

Requires the optional Optuna extra for the default optimizer.  No external API,
paid call, model download, or GPU is used.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

from optimizer_platform.contracts.candidate import canonical_hash
from optimizer_platform.interfaces.cli.main import main


class _Handler(BaseHTTPRequestHandler):
    requests: ClassVar[list[dict]] = []

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length))
        type(self).requests.append(payload)
        model = payload["model"]
        index = int(payload["messages"][0]["content"])
        score = ([0.1, 0.2] if model == "base" else [0.9, 0.8])[index]
        cost = 300_000 if model == "base" else 250_000
        body = json.dumps(
            {
                "choices": [{"message": {"content": json.dumps({"score": score})}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                "cost_micro_usd": cost,
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        return


def _write_config(path: Path, port: int) -> None:
    verifier = [
        sys.executable,
        "-c",
        "import json; from pathlib import Path; data=json.loads(Path('response.txt').read_text()); print(json.dumps({'score': data['score'], 'success': True}))",
    ]
    tasks = [
        {
            "task_id": f"t{index}",
            "revision": "r1",
            "split": "validation",
            "input": str(index - 1),
            "verifier_ref": "score",
            "environment_digest": "env-1",
        }
        for index in (1, 2)
    ]
    registry = [
        {
            "task_id": task["task_id"],
            "revision": "r1",
            "verifier_ref": "score",
            "split": "validation",
            "environment_digest": "env-1",
            "verifier_revision": "verifier-1",
        }
        for task in tasks
    ]
    config = {
        "executor": "model_backend",
        "workspace_root": str(path.parent / "workspaces"),
        "tasks": tasks,
        "task_registry": registry,
        "verifiers": {"score": verifier},
        "timeout_seconds": 2,
        "model_backend": {
            "base_url": f"http://127.0.0.1:{port}/v1",
            "api_key_env": None,
            "timeout": 2,
        },
        "optimizer": {
            "type": "optuna",
            "parameter": "model_ref",
            "choices": ["candidate"],
            "cost_breakdown": {
                "target_agent": "NOT_APPLICABLE",
                "candidate_generation": "NOT_APPLICABLE",
                "reflection": "NOT_APPLICABLE",
                "judge": "NOT_APPLICABLE",
                "retries": "NOT_APPLICABLE",
                "local_compute": 0,
            },
        },
        "reservation_micro_usd": 1_000_000,
        "baseline_reservation_micro_usd": 1_000_000,
        "cost_known": True,
    }
    path.write_text(json.dumps(config), encoding="utf-8")


def run() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--work", type=Path)
    args = parser.parse_args()
    temporary = None
    if args.work is None:
        temporary = tempfile.TemporaryDirectory(prefix="optimizer-executable-")
        work = Path(temporary.name)
    else:
        work = args.work
        work.mkdir(parents=True, exist_ok=True)
    _Handler.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        config_path = work / "runtime.json"
        _write_config(config_path, server.server_port)
        db = work / "experiment.sqlite"
        prefix = ["--db", str(db)]
        assert main([*prefix, "experiment", "create", "--id", "e", "--budget", "10000000", "--floor", "0.5", "--min-samples", "2", "--baseline-model", "base", "--candidate-model", "candidate"]) == 0
        baseline_hash = canonical_hash({"model_ref": "base", "prompt_ref": "p1"})
        assert main([*prefix, "deployment", "promote", "--hash", baseline_hash, "--evaluated", baseline_hash]) == 0
        first_code = main([*prefix, "experiment", "run", "--id", "e", "--runtime-config", str(config_path)])
        second_code = main([*prefix, "experiment", "run", "--id", "e", "--runtime-config", str(config_path)])
        rollback_code = main([*prefix, "deployment", "rollback"])
        print(json.dumps({"first_exit": first_code, "restart_exit": second_code, "rollback_exit": rollback_code, "mock_model_calls": len(_Handler.requests)}, indent=2))
        return 0 if first_code == second_code == rollback_code == 0 and len(_Handler.requests) == 4 else 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        if temporary is not None:
            temporary.cleanup()


if __name__ == "__main__":
    raise SystemExit(run())
