from __future__ import annotations

import json
import sys

from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore
from optimizer_platform.interfaces.cli.main import main


def test_executable_cli_runtime_config_promotes_and_resumes(tmp_path, capsys) -> None:
    command = [
        sys.executable,
        "-c",
        (
            "from pathlib import Path; import time; text=Path('input.txt').read_text(); "
            "time.sleep(0.05 if text == '1' else 0); "
            "score={'1': 0.1, '10': 0.9, '11': 0.8}[text]; "
            "Path('score.txt').write_text(str(score))"
        ),
    ]
    verifier = [
        sys.executable,
        "-c",
        (
            "import json; from pathlib import Path; score=float(Path('score.txt').read_text()); "
            "print(json.dumps({'score': score, 'success': True}))"
        ),
    ]
    tasks = [
        {
            "task_id": f"t{index}",
            "revision": "r1",
            "split": "validation",
            "input": str(index),
            "command": command,
            "verifier_ref": "score",
            "environment_digest": "env-1",
        }
        for index in (10, 11)
    ]
    db = tmp_path / "runtime-cli.sqlite"
    store = SqliteStore(db)
    store.create_experiment(
        experiment_id="e",
        baseline={"model_ref": "base", "context_policy": {"max_chars": 1}},
        candidate={"model_ref": "candidate", "context_policy": {"max_chars": 2}},
        budget_limit=10_000_000,
        quality_floor=0.5,
        tolerance=0.0,
        min_samples=2,
        baseline_quality=0.1,
        candidate_quality=0.85,
    )
    spec = store.get_experiment("e")
    assert spec is not None
    store.promote(spec["baseline_hash"], spec["baseline_hash"], 0)
    store.close()
    runtime = {
        "executor": "local",
        "workspace_root": str(tmp_path / "workspaces"),
        "tasks": tasks,
        "task_registry": [
            {
                "task_id": task["task_id"],
                "revision": "r1",
                "verifier_ref": "score",
                "split": "validation",
                "environment_digest": "env-1",
                "verifier_revision": "verifier-1",
            }
            for task in tasks
        ],
        "verifiers": {"score": verifier},
        "allowed_commands": [command],
        "timeout_seconds": 2,
        "local_compute_rate_micro_usd_per_second": 1_000_000,
        "optimizer": {"type": "none"},
        "reservation_micro_usd": 1_000_000,
        "baseline_reservation_micro_usd": 1_000_000,
    }
    runtime_path = tmp_path / "runtime.json"
    runtime_path.write_text(json.dumps(runtime))
    prefix = ["--db", str(db), "experiment", "run", "--id", "e"]

    code = main([*prefix, "--runtime-config", str(runtime_path)])
    first = json.loads(capsys.readouterr().out)
    assert code == 0, first
    assert first["gate"] == "PASS"
    assert first["promoted"] is True

    code = main([*prefix, "--runtime-config", str(runtime_path)])
    second = json.loads(capsys.readouterr().out)
    assert code == 0
    assert second["resumed"] is True
    assert second["trial_count"] == 1
