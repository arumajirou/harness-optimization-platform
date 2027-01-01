from __future__ import annotations

import json
import sys

import pytest

from optimizer_platform.bootstrap.runtime import (
    RuntimeConfigError,
    build_executable_application,
    load_runtime_config,
)
from optimizer_platform.contracts.capabilities import CAP_REASONING_SETTINGS
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore
from optimizer_platform.integrations.evaluators.independent import IndependentVerifier
from optimizer_platform.integrations.models.model_runner import ModelBackendRunner
from optimizer_platform.integrations.sandboxes.local import LocalSandboxRunner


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


def test_runtime_config_builds_local_application_and_persists_execution_spec(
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


def test_runtime_config_builds_loopback_model_backend_without_connecting(
    tmp_path,
) -> None:
    config = _config(tmp_path)
    config["executor"] = "model_backend"
    config["model_backend"] = {
        "base_url": "http://127.0.0.1:8080/v1",
        "timeout": 2,
        "api_key_env": None,
    }
    path = _write(tmp_path, config)
    store = SqliteStore(tmp_path / "model-runtime.sqlite")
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

    application = build_executable_application(store, "e", load_runtime_config(path))

    assert isinstance(application.runner, ModelBackendRunner)
    store.close()


def test_runtime_config_preserves_model_backend_options_without_connecting(
    tmp_path,
) -> None:
    config = _config(tmp_path)
    config["executor"] = "model_backend"
    config["model_backend"] = {
        "base_url": "http://127.0.0.1:8080/v1",
        "model_ref": "mock-model",
        "api_key_env": None,
        "timeout_seconds": 2,
        "max_attempts": 2,
        "reasoning_policy": {"budget": 1},
        "reasoning_supported": True,
        "input_price_micro_usd_per_token": 1,
        "output_price_micro_usd_per_token": 2,
        "allow_external": False,
    }
    store = SqliteStore(tmp_path / "model-options.sqlite")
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

    application = build_executable_application(
        store, "e", load_runtime_config(_write(tmp_path, config))
    )

    assert isinstance(application.runner, ModelBackendRunner)
    assert application.runner.capabilities().supports(
        frozenset({CAP_REASONING_SETTINGS})
    )
    store.close()


def test_runtime_config_wraps_model_backend_with_residency_guard(tmp_path) -> None:
    from optimizer_platform.integrations.models.residency_guard import (
        ResidencyGuardedModelBackend,
    )

    config = _config(tmp_path)
    config["executor"] = "model_backend"
    config["model_backend"] = {"base_url": "http://127.0.0.1:8080/v1", "timeout": 2, "api_key_env": None}
    config["model_residency"] = {
        "budget_mib": 15000,
        "ttl_seconds": 600,
        "queue_maxsize": 4,
        "bindings": {"default": "mock-model"},
        "aliases": {"legacy-id": "mock-model"},
        "model_fingerprints": {"mock-model": "fp-1"},
        "vram_mib": 8192,
    }
    path = _write(tmp_path, config)
    store = SqliteStore(tmp_path / "residency-runtime.sqlite")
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
    application = build_executable_application(store, "e", load_runtime_config(path))
    assert isinstance(application.runner, ModelBackendRunner)
    assert isinstance(application.runner._backend, ResidencyGuardedModelBackend)
    store.close()


def test_runtime_config_rejects_unknown_residency_settings(tmp_path) -> None:
    config = _config(tmp_path)
    config["executor"] = "model_backend"
    config["model_backend"] = {"base_url": "http://127.0.0.1:8080/v1", "timeout": 2, "api_key_env": None}
    config["model_residency"] = {"budget_mib": 100, "quiet_mode": True}
    path = _write(tmp_path, config)
    store = SqliteStore(tmp_path / "residency-bad.sqlite")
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
    with pytest.raises(RuntimeConfigError, match="unknown model_residency"):
        build_executable_application(store, "e", load_runtime_config(path))
    store.close()


def _residency_store(tmp_path, name: str):
    store = SqliteStore(tmp_path / name)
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
    return store


def test_runtime_config_require_model_residency_fails_closed_without_section(tmp_path) -> None:
    # P0-01: protected production paths must not run unguarded
    config = _config(tmp_path)
    config["executor"] = "model_backend"
    config["model_backend"] = {"base_url": "http://127.0.0.1:8080/v1", "timeout": 2, "api_key_env": None}
    config["require_model_residency"] = True
    store = _residency_store(tmp_path, "residency-required.sqlite")
    with pytest.raises(RuntimeConfigError, match="require_model_residency"):
        build_executable_application(store, "e", load_runtime_config(_write(tmp_path, config)))
    store.close()


def test_runtime_config_enforce_rejects_zero_vram_reservation(tmp_path) -> None:
    # P0-03: a zero reservation would bypass the GPU lease entirely
    config = _config(tmp_path)
    config["executor"] = "model_backend"
    config["model_backend"] = {"base_url": "http://127.0.0.1:8080/v1", "timeout": 2, "api_key_env": None}
    config["model_residency"] = {"enforce": True, "vram_mib": 0, "model_fingerprints": {"mock-model": "fp-1"}}
    store = _residency_store(tmp_path, "residency-zerovram.sqlite")
    with pytest.raises(RuntimeConfigError, match="vram_mib"):
        build_executable_application(store, "e", load_runtime_config(_write(tmp_path, config)))
    store.close()
