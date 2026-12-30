from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from test_executable_cli import _run

from optimizer_platform.contracts.candidate import canonical_hash


def test_optuna_real_adapter_through_executable_cli(
    tmp_path, capsys, monkeypatch
) -> None:
    pytest.importorskip("optuna")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length))
            requests.append(payload)
            model = payload["model"]
            index = int(payload["messages"][0]["content"])
            score = ([0.1, 0.2] if model == "base" else [0.9, 0.8])[index]
            cost = 300_000 if model == "base" else 250_000
            body = json.dumps(
                {
                    "choices": [{"message": {"content": json.dumps({"score": score})}}],
                    "usage": {
                        "prompt_tokens": 1,
                        "completion_tokens": 1,
                        "total_tokens": 2,
                    },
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

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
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
            "workspace_root": str(tmp_path / "workspaces"),
            "tasks": tasks,
            "task_registry": registry,
            "verifiers": {"score": verifier},
            "timeout_seconds": 2,
            "model_backend": {
                "base_url": f"http://127.0.0.1:{server.server_port}/v1",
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
        config_path = tmp_path / "runtime.json"
        config_path.write_text(json.dumps(config))
        db = str(tmp_path / "optuna.sqlite")
        prefix = ("--db", db)
        code, _ = _run(
            capsys,
            *prefix,
            "experiment",
            "create",
            "--id",
            "e",
            "--budget",
            "10000000",
            "--floor",
            "0.5",
            "--min-samples",
            "2",
            "--baseline-model",
            "base",
            "--candidate-model",
            "candidate",
        )
        assert code == 0
        baseline_hash = canonical_hash({"model_ref": "base", "prompt_ref": "p1"})
        code, _ = _run(
            capsys,
            *prefix,
            "deployment",
            "promote",
            "--hash",
            baseline_hash,
            "--evaluated",
            baseline_hash,
        )
        assert code == 0

        code, first = _run(
            capsys,
            *prefix,
            "experiment",
            "run",
            "--id",
            "e",
            "--runtime-config",
            str(config_path),
        )
        assert code == 0
        assert first["gate"] == "PASS"
        assert first["promoted"] is True
        assert first["candidate_hash"] != baseline_hash
        assert len(requests) == 4

        code, second = _run(
            capsys,
            *prefix,
            "experiment",
            "run",
            "--id",
            "e",
            "--runtime-config",
            str(config_path),
        )
        assert code == 0
        assert second["resumed"] is True
        assert len(requests) == 4

        code, deployment = _run(capsys, *prefix, "deployment", "rollback")
        assert code == 0
        assert deployment["active"] == baseline_hash
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
