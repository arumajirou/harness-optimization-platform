from __future__ import annotations

import json
import sys

import pytest

from optimizer_platform.bootstrap.runtime import (
    RuntimeConfigError,
    build_executable_application,
    load_runtime_config,
)
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore
from optimizer_platform.integrations.evaluators.independent import IndependentVerifier
from optimizer_platform.integrations.sandboxes.local import LocalSandboxRunner
from optimizer_platform.integrations.sandboxes.local_harness import LocalHarnessExecutor


def _config(tmp_path) -> dict:
    command = [
        sys.executable,
        "-c",
        "from pathlib import Path; Path('score.txt').write_text('1')",
    ]
    verifier = [
        sys.executable,
        "-c",
        "import json; print(json.dumps({'score': 1, 'success': True}))",
    ]
    task = {
        "task_id": "t1",
        "revision": "r1",
        "split": "validation",
        "input": "hello",
        "command": command,
        "verifier_ref": "score",
        "environment_digest": "env-1",
    }
    return {
        "executor": "local",
        "workspace_root": str(tmp_path / "workspaces"),
        "tasks": [task],
        "task_registry": [
            {
                "task_id": "t1",
                "revision": "r1",
                "verifier_ref": "score",
                "split": "validation",
                "environment_digest": "env-1",
                "verifier_revision": "verifier-1",
            }
        ],
        "verifiers": {"score": verifier},
        "allowed_commands": [command],
        "timeout_seconds": 2,
        "local_compute_rate_micro_usd_per_second": 1000,
        "optimizer": {"type": "none"},
        "reservation_micro_usd": 1_000_000,
        "baseline_reservation_micro_usd": 1_000_000,
    }


def _write(tmp_path, config: dict):
    path = tmp_path / "runtime.json"
    path.write_text(json.dumps(config))
    return path


def test_runtime_config_rejects_secret_values(tmp_path) -> None:
    config = _config(tmp_path)
    config["model_backend"] = {"api_key": "do-not-store"}
    path = _write(tmp_path, config)
    with pytest.raises(RuntimeConfigError, match="secret"):
        load_runtime_config(path)


def test_runtime_config_rejects_external_live_model_opt_in(tmp_path) -> None:
    config = _config(tmp_path)
    config["executor"] = "model_backend"
    config["model_backend"] = {
        "base_url": "https://api.example.com/v1",
        "allow_external": True,
    }
    path = _write(tmp_path, config)
    with pytest.raises(RuntimeConfigError, match="external"):
        load_runtime_config(path)


def test_runtime_config_builds_application_and_persists_execution_spec(
    tmp_path,
) -> None:
    config = _config(tmp_path)
    path = _write(tmp_path, config)
    store = SqliteStore(tmp_path / "runtime.sqlite")
    store.create_experiment(
        experiment_id="e",
        baseline={"model_ref": "base"},
        candidate={"model_ref": "candidate"},
        budget_limit=10_000_000,
        quality_floor=0.5,
        tolerance=0.0,
        min_samples=2,
        baseline_quality=1.0,
        candidate_quality=1.0,
    )

    loaded = load_runtime_config(path)
    application = build_executable_application(store, "e", loaded)

    assert isinstance(application.runner, LocalSandboxRunner)
    assert isinstance(application.evaluator, IndependentVerifier)
    spec = store.get_experiment("e")
    assert spec is not None
    assert spec["execution_mode"] == "executable"
    assert spec["tasks"][0]["task_id"] == "t1"
    assert spec["verifier_revision"] == "verifier-1"
    store.close()


def test_runtime_builds_extended_local_executor(tmp_path) -> None:
    config = _config(tmp_path)
    config["execution_mode"] = "parallel"
    store = SqliteStore(tmp_path / "extended-runtime.sqlite")
    store.create_experiment(
        experiment_id="e",
        baseline={"model_ref": "base"},
        candidate={"model_ref": "candidate", "execution_mode": "parallel"},
        budget_limit=10_000_000,
        quality_floor=0.5,
        tolerance=0.0,
        min_samples=2,
        baseline_quality=1.0,
        candidate_quality=1.0,
    )

    application = build_executable_application(
        store, "e", load_runtime_config(_write(tmp_path, config))
    )

    assert isinstance(application.runner, LocalHarnessExecutor)
    assert isinstance(application.runner, LocalSandboxRunner)
    store.close()


def test_runtime_rejects_unapproved_nested_step_command(tmp_path) -> None:
    config = _config(tmp_path)
    main_command = config["tasks"][0]["command"]
    rejected = [sys.executable, "-c", "pass"]
    config["execution_mode"] = "dag"
    config["tasks"][0]["steps"] = [
        {"id": "a", "command": main_command},
        {"id": "b", "command": rejected, "depends_on": ["a"]},
    ]
    path = _write(tmp_path, config)

    with pytest.raises(RuntimeConfigError, match="allowlist|allowed"):
        load_runtime_config(path)


def test_runtime_accepts_steps_without_a_top_level_command(tmp_path) -> None:
    config = _config(tmp_path)
    main_command = config["tasks"][0].pop("command")
    config["execution_mode"] = "dag"
    config["tasks"][0]["steps"] = [{"id": "a", "command": main_command}]
    path = _write(tmp_path, config)

    loaded = load_runtime_config(path)
    store = SqliteStore(tmp_path / "steps-runtime.sqlite")
    store.create_experiment(
        experiment_id="e",
        baseline={"model_ref": "base"},
        candidate={"model_ref": "candidate", "execution_mode": "dag"},
        budget_limit=10_000_000,
        quality_floor=0.5,
        tolerance=0.0,
        min_samples=2,
        baseline_quality=1.0,
        candidate_quality=1.0,
    )
    application = build_executable_application(store, "e", loaded)
    assert isinstance(application.runner, LocalHarnessExecutor)
    store.close()
