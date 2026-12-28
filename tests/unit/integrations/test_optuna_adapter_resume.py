"""F01 adapter: durable study binding orchestration without the real SDK.

The pinned-SDK job lives in tests/integration/test_optuna_resume.py; this
file verifies the same post-conditions with a fake SDK surface and a fake
binding store so the system-python suite covers the resume contract.
"""

from __future__ import annotations

import pytest

from optimizer_platform.contracts.candidate import CandidateVersion
from optimizer_platform.contracts.study import (
    SearchSpecMismatchError,
    StudyBinding,
    StudyMissingError,
)
from optimizer_platform.integrations.optimizers.optuna_adapter import OptunaOptimizer

_STORAGE = "sqlite:///optuna.sqlite"


class FakeTrial:
    def __init__(self, number: int) -> None:
        self.number = number
        self.params: dict[str, object] = {}

    def suggest_categorical(self, name: str, choices) -> str:
        value = next(iter(choices))
        self.params[name] = value
        return value

    def suggest_int(self, name: str, low: int, high: int) -> int:
        self.params[name] = high
        return high


class FakeStudy:
    def __init__(self, name: str) -> None:
        self.name = name
        self.ask_count = 0
        self.told: list[tuple] = []

    def ask(self) -> FakeTrial:
        self.ask_count += 1
        return FakeTrial(self.ask_count - 1)

    def tell(self, trial, values=None, state=None) -> None:
        self.told.append((trial, values, state))


class FakeOptunaModule:
    """Minimal stand-in for the pinned SDK study open/create surface."""

    __version__ = "5.1.0-fake"

    def __init__(self) -> None:
        self.studies: dict[str, FakeStudy] = {}
        self.create_calls: list[tuple] = []
        self.load_calls: list[tuple] = []

    def create_study(self, *, study_name=None, storage=None, direction="maximize", load_if_exists=False):
        self.create_calls.append((study_name, storage, direction, load_if_exists))
        existing = self.studies.get(study_name)
        if existing is not None:
            if not load_if_exists:
                raise RuntimeError("DuplicatedStudyError")
            return existing
        study = FakeStudy(study_name)
        self.studies[study_name] = study
        return study

    def load_study(self, *, study_name, storage):
        self.load_calls.append((study_name, storage))
        if study_name not in self.studies:
            raise KeyError("Record does not exist.")
        return self.studies[study_name]


class FakeBindingStore:
    def __init__(self) -> None:
        self.rows: list[StudyBinding] = []

    def get_study_binding(self, experiment_id: str, optimizer_id: str):
        for row in self.rows:
            if row.experiment_id == experiment_id and row.optimizer_id == optimizer_id:
                return row
        return None

    def bind_study(
        self,
        experiment_id: str,
        optimizer_id: str,
        storage_ref: str,
        study_name: str,
        search_digest: str,
        sdk_version=None,
    ) -> StudyBinding:
        for row in self.rows:
            if row.experiment_id == experiment_id and row.optimizer_id == optimizer_id:
                return row
        for row in self.rows:
            if (row.storage_ref, row.study_name) == (storage_ref, study_name):
                raise ValueError("study binding conflict")
        binding = StudyBinding(
            binding_id=f"b{len(self.rows)}",
            experiment_id=experiment_id,
            optimizer_id=optimizer_id,
            storage_ref=storage_ref,
            study_name=study_name,
            search_digest=search_digest,
            sdk_version=sdk_version,
            revision=1,
            created_at="fake",
        )
        self.rows.append(binding)
        return binding


@pytest.fixture()
def fake_optuna(monkeypatch):
    module = FakeOptunaModule()
    monkeypatch.setattr(OptunaOptimizer, "_load_optuna", staticmethod(lambda: module))
    return module


def _optimizer(**kwargs) -> OptunaOptimizer:
    return OptunaOptimizer(
        parameter="model_ref", choices=["candidate"], storage=_STORAGE, **kwargs
    )


def _parent() -> CandidateVersion:
    return CandidateVersion(config={"model_ref": "base"})


def test_fresh_resume_binds_and_creates_named_study(fake_optuna) -> None:
    store = FakeBindingStore()
    optimizer = _optimizer()
    optimizer.resume_study(store, "e")

    binding = store.get_study_binding("e", "optuna")
    assert binding is not None
    assert binding.study_name == "harness-e"
    assert binding.storage_ref == _STORAGE
    assert binding.sdk_version == "5.1.0-fake"
    assert len(fake_optuna.studies) == 1
    proposal = optimizer.ask(_parent(), {})
    assert proposal.config_diff["model_ref"] == "candidate"


def test_resume_reopens_the_bound_study_without_creating(fake_optuna) -> None:
    store = FakeBindingStore()
    _optimizer().resume_study(store, "e")
    creates_after_first = len(fake_optuna.create_calls)

    reopened = _optimizer()
    reopened.resume_study(store, "e")

    assert len(fake_optuna.create_calls) == creates_after_first
    assert fake_optuna.load_calls == [("harness-e", _STORAGE)]
    assert reopened.ask(_parent(), {}).config_diff["model_ref"] == "candidate"


def test_spec_mismatch_raises_without_creating_replacement(fake_optuna) -> None:
    store = FakeBindingStore()
    _optimizer().resume_study(store, "e")
    mismatched = _optimizer(low=2)

    with pytest.raises(SearchSpecMismatchError):
        mismatched.resume_study(store, "e")

    assert len(fake_optuna.studies) == 1
    assert fake_optuna.load_calls == []


def test_deleted_bound_study_raises_missing_without_recreating(fake_optuna) -> None:
    store = FakeBindingStore()
    _optimizer().resume_study(store, "e")
    del fake_optuna.studies["harness-e"]

    with pytest.raises(StudyMissingError):
        _optimizer().resume_study(store, "e")

    assert fake_optuna.studies == {}


def test_injected_study_and_ephemeral_run_skip_binding(fake_optuna) -> None:
    store = FakeBindingStore()
    injected = OptunaOptimizer(study=FakeStudy("injected"))
    injected.resume_study(store, "e")
    assert store.rows == []

    ephemeral = OptunaOptimizer()
    ephemeral.resume_study(store, "e")
    assert store.rows == []


def test_ask_before_bind_is_rejected(fake_optuna) -> None:
    optimizer = _optimizer()
    with pytest.raises(RuntimeError, match="resume_study"):
        optimizer.ask(_parent(), {})


def test_wrapped_storage_race_retries_and_converges(monkeypatch) -> None:
    """SQLAlchemy-wrapped integrity races are retried, not propagated."""

    module = FakeOptunaModule()
    original_create = module.create_study
    state = {"calls": 0}

    class WrappedIntegrityError(Exception):
        pass

    WrappedIntegrityError.__name__ = "IntegrityError"

    def flaky_create(**kwargs):
        state["calls"] += 1
        if state["calls"] == 1:
            # The concurrent initializer wins the storage bootstrap: its
            # study becomes visible on the next reconcile attempt.
            module.studies.setdefault(kwargs["study_name"], FakeStudy(kwargs["study_name"]))
            error = WrappedIntegrityError("UNIQUE constraint failed: alembic_version")
            error.orig = None  # type: ignore[attr-defined]
            raise error
        return original_create(**kwargs)

    # debt3 allowlist: test double replaces the fake module's SDK function;
    # the runtime assignment is unchanged.
    module.create_study = flaky_create  # type: ignore[method-assign]
    monkeypatch.setattr(OptunaOptimizer, "_load_optuna", staticmethod(lambda: module))

    store = FakeBindingStore()
    optimizer = _optimizer()
    optimizer.resume_study(store, "e")

    binding = store.get_study_binding("e", "optuna")
    assert binding is not None and binding.study_name == "harness-e"
    assert len(module.studies) == 1
    assert optimizer.ask(_parent(), {}).config_diff["model_ref"] == "candidate"


def test_wrapped_operational_storage_race_retries_and_converges(monkeypatch) -> None:
    """SQLAlchemy-wrapped operational races are retried, not propagated.

    The concurrent initializer can lose the storage bootstrap with
    ``table ... already exists`` surfaced as a wrapped OperationalError,
    the same race shape the two-process initialization job observes.
    """

    module = FakeOptunaModule()
    original_create = module.create_study
    state = {"calls": 0}

    class WrappedOperationalError(Exception):
        pass

    WrappedOperationalError.__name__ = "OperationalError"

    def flaky_create(**kwargs):
        state["calls"] += 1
        if state["calls"] == 1:
            module.studies.setdefault(kwargs["study_name"], FakeStudy(kwargs["study_name"]))
            error = WrappedOperationalError(
                "(sqlite3.OperationalError) table alembic_version already exists"
            )
            error.orig = None  # type: ignore[attr-defined]
            raise error
        return original_create(**kwargs)

    # debt3 allowlist: test double replaces the fake module's SDK function;
    # the runtime assignment is unchanged.
    module.create_study = flaky_create  # type: ignore[method-assign]
    monkeypatch.setattr(OptunaOptimizer, "_load_optuna", staticmethod(lambda: module))

    store = FakeBindingStore()
    optimizer = _optimizer()
    optimizer.resume_study(store, "e")

    binding = store.get_study_binding("e", "optuna")
    assert binding is not None and binding.study_name == "harness-e"
    assert len(module.studies) == 1
    # The raced attempt already committed the binding; the retry converges
    # through it (load_study) instead of creating the study again.
    assert state["calls"] == 1


def test_creator_retry_after_lost_bootstrap_race_creates_study(monkeypatch) -> None:
    """The process that committed the binding keeps owning creation.

    When the binding commit lands but ``create_study`` loses the storage
    bootstrap race, a retry must not degrade to ``load_study`` only: the
    owner recreates until the study exists instead of deadlocking both
    initializers into StudyMissingError.
    """

    module = FakeOptunaModule()
    original_create = module.create_study
    state = {"calls": 0}

    class WrappedOperationalError(Exception):
        pass

    WrappedOperationalError.__name__ = "OperationalError"

    def flaky_create(**kwargs):
        state["calls"] += 1
        if state["calls"] == 1:
            # Lose the bootstrap race without creating the study.
            raise WrappedOperationalError("table alembic_version already exists")
        return original_create(**kwargs)

    # debt3 allowlist: test double replaces the fake module's SDK function;
    # the runtime assignment is unchanged.
    module.create_study = flaky_create  # type: ignore[method-assign]
    monkeypatch.setattr(OptunaOptimizer, "_load_optuna", staticmethod(lambda: module))

    store = FakeBindingStore()
    optimizer = _optimizer()
    optimizer.resume_study(store, "e")

    binding = store.get_study_binding("e", "optuna")
    assert binding is not None and binding.study_name == "harness-e"
    assert state["calls"] == 2  # the owner retried creation, not load_study
    assert "harness-e" in module.studies
    assert optimizer.ask(_parent(), {}).config_diff["model_ref"] == "candidate"