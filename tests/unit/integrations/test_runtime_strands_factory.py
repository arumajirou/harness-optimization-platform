"""Debt1: runtime._optimizer factory wiring for StrandsStudySession (F08 debt).

F08 left the factory unwired (f08-report unresolved item 3): the CLI direct
path (``--runtime-config`` -> ``build_executable_application``) could not
produce a Strands session.  These tests pin the wiring offline through the
``sdk_module`` injection convention; study binding/resume reuse the F01/F02
foundation.  The real-SDK factory test is a declarative skip in system python
(skip != PASS) and runs in the pinned strands venv.  Counterexample (a)
asserts the factory's clear error when the SDK is absent; counterexample (b)
asserts missing/invalid strands settings are rejected, never guessed.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from types import SimpleNamespace

import pytest

from optimizer_platform.bootstrap.runtime import (
    RuntimeConfigError,
    _optimizer,
    build_executable_application,
    load_runtime_config,
)
from optimizer_platform.contracts.candidate import CandidateVersion
from optimizer_platform.contracts.capabilities import CAP_RESUME
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore
from optimizer_platform.integrations.optimizers.strands_evals import StrandsStudySession


class _FakeOneOf:
    def __init__(self, *options, default=None):
        self.options = tuple(options)
        self.default = default


class _FakeCase:
    def __init__(self, *, name, input, expected_output):
        self.name = name
        self.input = input
        self.expected_output = expected_output


class _FakeExperiment:
    def __init__(self, *, cases, evaluators):
        self.cases = list(cases)
        self.evaluators = list(evaluators)


class _FakeContains:
    def __init__(self, value):
        self.value = value


class _FakeBudget:
    def __init__(self, *, max_rollouts, max_iterations=None):
        self.max_rollouts = max_rollouts
        self.max_iterations = max_iterations


class _FakeSplit:
    def __init__(self, **roles):
        self.roles = roles


def _fake_sdk_module():
    return SimpleNamespace(
        OneOf=_FakeOneOf,
        Case=_FakeCase,
        Experiment=_FakeExperiment,
        Contains=_FakeContains,
        Budget=_FakeBudget,
        Split=_FakeSplit,
    )


def _strands_config(tmp_path, **optimizer_overrides) -> dict:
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
    optimizer = {
        "type": "strands",
        "base_dir": str(tmp_path / "strands-runs"),
        "space": {
            "model_ref": {
                "kind": "OneOf",
                "options": ["base", "candidate"],
                "default": "base",
            }
        },
        "cases": [
            {
                "name": f"case-{i}",
                "input": f"question-{i}",
                "expected_output": f"answer-{i}",
            }
            for i in range(4)
        ],
        "evaluators": [{"kind": "Contains", "args": ["candidate"]}],
        "task_template": "{model_ref}:{case.input}",
        "seed": 7,
        "budget": {"max_rollouts": 80, "max_iterations": 1},
        "proposals_per_iteration": 2,
    }
    optimizer.update(optimizer_overrides)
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
        "optimizer": optimizer,
        "reservation_micro_usd": 1_000_000,
        "baseline_reservation_micro_usd": 1_000_000,
    }


def _experiment_store(tmp_path, name: str) -> SqliteStore:
    store = SqliteStore(tmp_path / name)
    store.create_experiment(
        experiment_id="e-debt1",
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


# --------------------------------------------------------------------------
# Green: factory wiring through the injection convention.
# --------------------------------------------------------------------------


def test_factory_builds_strands_session_from_config(tmp_path) -> None:
    config = _strands_config(tmp_path)
    session = _optimizer(config, sdk_module=_fake_sdk_module(), sdk_version="fake-1.0")
    assert isinstance(session, StrandsStudySession)
    assert session.name() == "strands_evals"
    assert session.capabilities().supported == frozenset({CAP_RESUME})
    assert session.run_dir() is None
    twin = _optimizer(config, sdk_module=_fake_sdk_module(), sdk_version="fake-1.0")
    assert session.search_digest() == twin.search_digest()
    assert session.search_digest()


def test_load_runtime_config_accepts_strands_optimizer_type(tmp_path) -> None:
    config = _strands_config(tmp_path)
    path = tmp_path / "runtime.json"
    path.write_text(json.dumps(config))
    loaded = load_runtime_config(path)
    assert loaded["optimizer"]["type"] == "strands"


def test_factory_path_binds_study_and_rebuild_reuses_binding(tmp_path) -> None:
    config = _strands_config(tmp_path)
    store = _experiment_store(tmp_path, "debt1-binding.sqlite")
    try:
        application = build_executable_application(
            store,
            "e-debt1",
            config,
            sdk_module=_fake_sdk_module(),
            sdk_version="fake-1.0",
        )
        assert isinstance(application.optimizer, StrandsStudySession)
        binding = store.get_study_binding("e-debt1", "strands_evals")
        assert binding is not None
        assert binding.study_name == "harness-e-debt1"
        assert binding.storage_ref == config["optimizer"]["base_dir"]
        assert binding.sdk_version == "fake-1.0"
        # Rebuild reopens the same binding through the F01 foundation; the
        # factory path never forks the study history.
        build_executable_application(
            store,
            "e-debt1",
            config,
            sdk_module=_fake_sdk_module(),
            sdk_version="fake-1.0",
        )
        rebinding = store.get_study_binding("e-debt1", "strands_evals")
        assert rebinding is not None
        assert rebinding.binding_id == binding.binding_id
        assert rebinding.revision == binding.revision
    finally:
        store.close()


def test_build_task_from_template_renders_deterministically() -> None:
    from optimizer_platform.integrations.optimizers.strands_evals import (
        build_task_from_template,
    )

    build_task = build_task_from_template("{model_ref}:{case.input}", ["model_ref"])
    ctx = SimpleNamespace(values={"model_ref": "candidate"})
    case = SimpleNamespace(
        name="case-0", input="question-0", expected_output="answer-0"
    )
    assert build_task(ctx)(case) == "candidate:question-0"
    assert build_task(ctx)(case) == build_task(ctx)(case)


def test_build_task_from_template_rejects_unknown_placeholder() -> None:
    from optimizer_platform.integrations.optimizers.strands_evals import (
        build_task_from_template,
    )

    with pytest.raises(ValueError, match="placeholder"):
        build_task_from_template("{model_ref}:{case.bogus}", ["model_ref"])
    with pytest.raises(ValueError, match="placeholder"):
        build_task_from_template("{unknown}", ["model_ref"])


# --------------------------------------------------------------------------
# Counterexample (a): SDK-absent environment fails clearly at the factory.
# --------------------------------------------------------------------------


def test_factory_without_strands_sdk_raises_clear_error(tmp_path) -> None:
    if importlib.util.find_spec("strands_evals") is not None:
        pytest.skip(
            "strands SDK present: the clear-error counterexample belongs to "
            "the SDK-absent environment (skip != PASS)"
        )
    config = _strands_config(tmp_path)
    with pytest.raises(RuntimeError, match="strands-agents-evals"):
        _optimizer(config)


# --------------------------------------------------------------------------
# Counterexample (b): missing/invalid strands settings are rejected.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "missing", ["base_dir", "space", "cases", "evaluators", "task_template"]
)
def test_factory_rejects_missing_strands_settings(tmp_path, missing) -> None:
    config = _strands_config(tmp_path)
    del config["optimizer"][missing]
    with pytest.raises(RuntimeConfigError, match="strands"):
        _optimizer(config, sdk_module=_fake_sdk_module())


INVALID_STRANDS_SETTINGS = [
    ("base_dir", ""),
    ("space", {}),
    ("space", {"model_ref": {"kind": "Float", "min_value": 0, "max_value": 1}}),
    ("space", {"model_ref": {"kind": "OneOf", "options": []}}),
    ("space", {"model_ref": {"kind": "OneOf", "options": ["a", "a"]}}),
    ("space", {"model_ref": {"kind": "OneOf", "options": ["a"], "default": "b"}}),
    ("cases", []),
    ("cases", [{"name": "case-0", "input": "question-0"}]),
    ("evaluators", []),
    ("evaluators", [{"kind": "Bleu", "args": ["x"]}]),
    ("evaluators", [{"kind": "Contains", "args": []}]),
    ("task_template", ""),
    ("task_template", "{model_ref}:{case.bogus}"),
    ("task_template", "{unknown}"),
    ("seed", -1),
    ("seed", True),
    ("proposals_per_iteration", 0),
    ("budget", {"max_rollouts": -5}),
    ("budget", {"bogus": 1}),
    ("split", {"bogus": ["case-0"]}),
    ("split", {"train": ["case-9"]}),
    ("split", {"train": ["case-0", "case-0"]}),
]


@pytest.mark.parametrize("field,value", INVALID_STRANDS_SETTINGS)
def test_factory_rejects_invalid_strands_settings(tmp_path, field, value) -> None:
    config = _strands_config(tmp_path)
    config["optimizer"][field] = value
    with pytest.raises(RuntimeConfigError, match="strands"):
        _optimizer(config, sdk_module=_fake_sdk_module())


def test_factory_rejects_duplicate_case_names(tmp_path) -> None:
    config = _strands_config(tmp_path)
    config["optimizer"]["cases"].append(dict(config["optimizer"]["cases"][0]))
    with pytest.raises(RuntimeConfigError, match="duplicated"):
        _optimizer(config, sdk_module=_fake_sdk_module())


# --------------------------------------------------------------------------
# Real-SDK factory path: declarative skip in system python (skip != PASS),
# executed in the pinned strands venv.
# --------------------------------------------------------------------------


def test_real_sdk_factory_session_binds_and_asks_offline(tmp_path) -> None:
    pytest.importorskip("strands_evals")
    from importlib.metadata import version

    found = version("strands-agents-evals")
    assert found == "1.14.0", (
        f"pinned strands-agents-evals==1.14.0 required, found {found}"
    )

    config = _strands_config(tmp_path)
    config["optimizer"]["split"] = {
        "train": ["case-0", "case-1"],
        "validation": ["case-2"],
        "test": ["case-3"],
    }
    store = _experiment_store(tmp_path, "debt1-real.sqlite")
    try:
        session = _optimizer(config)  # production lazy import, no injection
        assert isinstance(session, StrandsStudySession)
        session.resume_study(store, "e-debt1")
        binding = store.get_study_binding("e-debt1", "strands_evals")
        assert binding is not None
        assert binding.sdk_version == "1.14.0"
        parent = CandidateVersion(
            config={"model_ref": "base", "context_policy": {"max_chars": 2}}
        )
        proposal = session.ask(parent, {})
        assert proposal.optimizer_source == "strands_evals"
        assert proposal.parent_hash == parent.hash
        assert proposal.changed_fields == ("model_ref",)
    finally:
        store.close()
