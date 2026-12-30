"""F02 adapter: durable ask/tell reconciliation without the real SDK.

The pinned-SDK job lives in tests/integration/test_optuna_reconciliation_real_sdk.py.
This file verifies the reconciliation post-conditions with a fake SDK study
surface and an in-memory binding store on system python: bindings recorded at
ask, intent saved before notification and TOLD recorded after, crash windows
closed by resume reconciliation (match -> TOLD, clearly undelivered -> owner
sends once, mismatch -> RECONCILE without resend), orphan upstream trials held,
and best-trial selection over TOLD bindings.
"""

from __future__ import annotations

import pytest

from optimizer_platform.contracts.candidate import CandidateVersion
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.execution import NOT_APPLICABLE, CostBreakdown
from optimizer_platform.contracts.reconciliation import FeedbackIntent, TrialBinding
from optimizer_platform.contracts.study import StudyBinding
from optimizer_platform.integrations.optimizers.optuna_adapter import OptunaOptimizer

_STORAGE = "sqlite:///optuna.sqlite"
_COST = CostBreakdown(
    target_agent=250_000,
    candidate_generation=NOT_APPLICABLE,
    reflection=NOT_APPLICABLE,
    judge=NOT_APPLICABLE,
    retries=NOT_APPLICABLE,
    local_compute=NOT_APPLICABLE,
)


class FakeTrial:
    def __init__(self, number: int) -> None:
        self.number = number
        self.state = "RUNNING"
        self.value: float | None = None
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
        self.trials: list[FakeTrial] = []
        self.ask_count = 0
        self.tell_calls = 0

    def ask(self) -> FakeTrial:
        trial = FakeTrial(self.ask_count)
        self.ask_count += 1
        self.trials.append(trial)
        return trial

    def tell(self, trial, values=None, state=None) -> None:
        self.tell_calls += 1
        if isinstance(trial, int):
            trial = next(item for item in self.trials if item.number == trial)
        if state is not None:
            trial.state = str(getattr(state, "name", state))
            trial.value = None
        else:
            trial.state = "COMPLETE"
            trial.value = float(values) if values is not None else trial.value

    def get_trials(self, deepcopy: bool = True) -> list[FakeTrial]:
        return list(self.trials)


class FakeOptunaModule:
    __version__ = "5.1.0-fake"

    def __init__(self) -> None:
        self.studies: dict[str, FakeStudy] = {}

    def create_study(
        self,
        *,
        study_name=None,
        storage=None,
        direction="maximize",
        load_if_exists=False,
    ):
        existing = self.studies.get(study_name)
        if existing is not None:
            if not load_if_exists:
                raise RuntimeError("DuplicatedStudyError")
            return existing
        study = FakeStudy(study_name)
        self.studies[study_name] = study
        return study

    def load_study(self, *, study_name, storage):
        if study_name not in self.studies:
            raise KeyError("Record does not exist.")
        return self.studies[study_name]


class FakeBindingStore:
    """In-memory TrialBindingStore + StudyBindingStore port implementation."""

    def __init__(self) -> None:
        self.bindings: list[dict] = []
        self.intents: dict[str, dict] = {}
        self.confirmations: list[dict] = []
        self.study_bindings: list[StudyBinding] = []
        self._next_binding = 0
        self._next_intent = 0
        self._next_confirmation = 0

    # --- StudyBindingStore (F01 port, needed by resume_study) ---

    def get_study_binding(self, experiment_id: str, optimizer_id: str):
        for row in self.study_bindings:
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
    ):
        existing = self.get_study_binding(experiment_id, optimizer_id)
        if existing is not None:
            return existing
        row = StudyBinding(
            binding_id=f"sb{len(self.study_bindings)}",
            experiment_id=experiment_id,
            optimizer_id=optimizer_id,
            storage_ref=storage_ref,
            study_name=study_name,
            search_digest=search_digest,
            sdk_version=sdk_version,
            revision=1,
            created_at="fake",
        )
        self.study_bindings.append(row)
        return row

    # --- TrialBindingStore (F02 port) ---

    def record_trial_binding(
        self,
        *,
        experiment_id,
        request_id=None,
        upstream_number=None,
        proposal_hash=None,
        candidate_hash=None,
        trial_id=None,
        state,
    ):
        assert state in {"ASK_PENDING", "PROPOSED", "TELL_PENDING", "TOLD", "RECONCILE"}
        for row in self.bindings:
            if (
                row["experiment_id"] == experiment_id
                and row["upstream_number"] == upstream_number
                and upstream_number is not None
            ):
                raise ValueError("duplicate upstream number")
        row = {
            "binding_id": f"tb{self._next_binding}",
            "experiment_id": experiment_id,
            "request_id": request_id,
            "upstream_number": upstream_number,
            "proposal_hash": proposal_hash,
            "candidate_hash": candidate_hash,
            "trial_id": trial_id,
            "state": state,
            "revision": 1,
            "created_at": "fake",
        }
        self._next_binding += 1
        self.bindings.append(row)
        return _binding(row)

    def list_trial_bindings(self, experiment_id):
        return [
            _binding(row)
            for row in self.bindings
            if row["experiment_id"] == experiment_id
        ]

    def update_trial_binding(
        self,
        binding_id,
        *,
        expected_revision,
        request_id=None,
        candidate_hash=None,
        trial_id=None,
        state=None,
    ):
        for row in self.bindings:
            if row["binding_id"] == binding_id:
                if row["revision"] != expected_revision:
                    return None
                if state is not None:
                    assert state in {
                        "ASK_PENDING",
                        "PROPOSED",
                        "TELL_PENDING",
                        "TOLD",
                        "RECONCILE",
                    }
                if request_id is not None:
                    row["request_id"] = request_id
                if candidate_hash is not None:
                    row["candidate_hash"] = candidate_hash
                if trial_id is not None:
                    row["trial_id"] = trial_id
                if state is not None:
                    row["state"] = state
                row["revision"] += 1
                return _binding(row)
        return None

    def record_feedback_intent(
        self,
        *,
        binding_id,
        upstream_number,
        report_id,
        outcome,
        value,
        payload_digest,
        state,
    ):
        assert state in {"TELL_PENDING", "TOLD", "RECONCILE"}
        for row in self.intents.values():
            if row["binding_id"] == binding_id:
                return _intent(row)
        row = {
            "intent_id": f"fi{self._next_intent}",
            "binding_id": binding_id,
            "upstream_number": upstream_number,
            "report_id": report_id,
            "outcome": outcome,
            "value": value,
            "payload_digest": payload_digest,
            "state": state,
            "revision": 1,
            "created_at": "fake",
        }
        self._next_intent += 1
        self.intents[row["intent_id"]] = row
        return _intent(row)

    def get_feedback_intent(self, binding_id):
        for row in self.intents.values():
            if row["binding_id"] == binding_id:
                return _intent(row)
        return None

    def set_feedback_intent_state(self, intent_id, state, expected_revision):
        row = self.intents.get(intent_id)
        if row is None or row["revision"] != expected_revision:
            return None
        assert state in {"TELL_PENDING", "TOLD", "RECONCILE"}
        row["state"] = state
        row["revision"] += 1
        return _intent(row)

    def record_confirmation_evaluation(
        self, *, experiment_id, candidate_hash, upstream_number, gate_status, report_id
    ):
        self._next_confirmation += 1
        self.confirmations.append(
            {
                "evaluation_id": f"ce{self._next_confirmation}",
                "experiment_id": experiment_id,
                "candidate_hash": candidate_hash,
                "upstream_number": upstream_number,
                "gate_status": gate_status,
                "report_id": report_id,
                "created_at": "fake",
            }
        )
        return f"ce{self._next_confirmation}"

    def list_confirmation_evaluations(self, experiment_id):
        return [
            row for row in self.confirmations if row["experiment_id"] == experiment_id
        ]


def _binding(row: dict) -> TrialBinding:
    return TrialBinding(**row)


def _intent(row: dict) -> FeedbackIntent:
    return FeedbackIntent(**row)


@pytest.fixture()
def module(monkeypatch):
    fake = FakeOptunaModule()
    monkeypatch.setattr(OptunaOptimizer, "_load_optuna", staticmethod(lambda: fake))
    return fake


def _optimizer() -> OptunaOptimizer:
    return OptunaOptimizer(
        parameter="model_ref",
        choices=["candidate"],
        storage=_STORAGE,
        cost_breakdown=_COST,
    )


def _resume(
    optimizer: OptunaOptimizer, store: FakeBindingStore, experiment_id: str = "e"
):
    optimizer.resume_study(store, experiment_id)
    return optimizer


def _parent() -> CandidateVersion:
    return CandidateVersion(config={"model_ref": "base"})


def _report(gate: str = "PASS", quality: float | None = 0.85) -> EvaluationReport:
    return EvaluationReport(
        gate_status=gate,
        quality=quality,
        candidate_hash="c" * 64,
        evidence_id="e:c:r1:1",
        task_revision="r1",
        environment_revision="env-1",
    )


def test_ask_records_binding_and_attach_links_local_identity(module) -> None:
    store = FakeBindingStore()
    optimizer = _resume(_optimizer(), store)

    proposal = optimizer.ask(_parent(), {})

    bindings = store.list_trial_bindings("e")
    assert len(bindings) == 1
    binding = bindings[0]
    assert binding.state == "ASK_PENDING"
    assert binding.upstream_number == 0
    assert binding.proposal_hash
    assert binding.candidate_hash is None

    attached = optimizer.attach_trial_binding(
        experiment_id="e",
        request_id="e:c:r1:1",
        trial_id="trial-1",
        candidate_hash="c" * 64,
        proposal=proposal,
    )
    assert attached is not None
    assert attached.state == "PROPOSED"
    assert attached.request_id == "e:c:r1:1"
    assert attached.trial_id == "trial-1"
    assert attached.candidate_hash == "c" * 64
    assert len(store.list_trial_bindings("e")) == 1


def test_ephemeral_and_injected_runs_record_nothing(module) -> None:
    store = FakeBindingStore()
    injected = OptunaOptimizer(study=FakeStudy("injected"))
    injected.resume_study(store, "e")
    injected.ask(_parent(), {})
    assert store.bindings == []

    ephemeral = OptunaOptimizer()
    ephemeral.resume_study(store, "e")
    ephemeral.ask(_parent(), {})
    assert store.bindings == []


def test_tell_saves_intent_before_notification_and_told_after(module) -> None:
    store = FakeBindingStore()
    optimizer = _resume(_optimizer(), store)
    proposal = optimizer.ask(_parent(), {})
    optimizer.attach_trial_binding(
        experiment_id="e",
        request_id="k",
        trial_id="t",
        candidate_hash="c" * 64,
        proposal=proposal,
    )

    optimizer.tell(proposal, _report())

    intent = store.get_feedback_intent(store.list_trial_bindings("e")[0].binding_id)
    assert intent is not None
    assert intent.state == "TOLD"
    assert intent.outcome == "PASS"
    assert intent.value == 0.85
    assert intent.report_id == "e:c:r1:1"
    assert store.list_trial_bindings("e")[0].state == "TOLD"
    assert module.studies["harness-e"].tell_calls == 1
    assert module.studies["harness-e"].trials[0].value == 0.85


def test_tell_separates_valueless_failure_from_zero(module) -> None:
    store = FakeBindingStore()
    optimizer = _resume(_optimizer(), store)
    first = optimizer.ask(_parent(), {})
    optimizer.attach_trial_binding(
        experiment_id="e",
        request_id="k1",
        trial_id="t1",
        candidate_hash="c1",
        proposal=first,
    )
    optimizer.tell(first, _report(gate="INCONCLUSIVE", quality=None))
    second = optimizer.ask(_parent(), {})
    optimizer.attach_trial_binding(
        experiment_id="e",
        request_id="k2",
        trial_id="t2",
        candidate_hash="c2",
        proposal=second,
    )
    optimizer.tell(second, _report(quality=0.0))

    bindings = {row.request_id: row for row in store.list_trial_bindings("e")}
    assert store.get_feedback_intent(bindings["k1"].binding_id).value is None
    assert store.get_feedback_intent(bindings["k2"].binding_id).value == 0.0
    study = module.studies["harness-e"]
    assert study.trials[0].state == "FAIL"
    assert study.trials[0].value is None
    assert study.trials[1].state == "COMPLETE"
    assert study.trials[1].value == 0.0


def test_reconcile_marks_matching_told_without_resending(module) -> None:
    store = FakeBindingStore()
    optimizer = _resume(_optimizer(), store)
    proposal = optimizer.ask(_parent(), {})
    optimizer.attach_trial_binding(
        experiment_id="e",
        request_id="k",
        trial_id="t",
        candidate_hash="c" * 64,
        proposal=proposal,
    )
    optimizer.tell(proposal, _report())
    study = module.studies["harness-e"]
    calls_after_tell = study.tell_calls

    # Simulate the crash window: the notification landed but the TOLD
    # bookkeeping did not (the process died right after study.tell).
    store.intents[next(iter(store.intents))]["state"] = "TELL_PENDING"
    store.intents[next(iter(store.intents))]["revision"] = 1
    row = store.bindings[0]
    row["state"] = "TELL_PENDING"

    reopened = _resume(_optimizer(), store)
    outcome = reopened.reconcile(store, "e")

    assert outcome.told == (row["binding_id"],)
    assert outcome.sent == ()
    assert study.tell_calls == calls_after_tell  # no resend
    assert store.get_feedback_intent(row["binding_id"]).state == "TOLD"
    assert store.list_trial_bindings("e")[0].state == "TOLD"
    assert outcome.best_candidate_hash == "c" * 64
    assert outcome.best_upstream_number == 0
    assert outcome.best_value == 0.85


def test_reconcile_sends_clearly_undelivered_notification_once(module) -> None:
    store = FakeBindingStore()
    optimizer = _resume(_optimizer(), store)
    proposal = optimizer.ask(_parent(), {})
    optimizer.attach_trial_binding(
        experiment_id="e",
        request_id="k",
        trial_id="t",
        candidate_hash="c" * 64,
        proposal=proposal,
    )
    # Crash window: the intent was saved, the notification never landed.
    store.record_feedback_intent(
        binding_id=store.list_trial_bindings("e")[0].binding_id,
        upstream_number=0,
        report_id="e:c:r1:1",
        outcome="PASS",
        value=0.85,
        payload_digest="d",
        state="TELL_PENDING",
    )
    study = module.studies["harness-e"]

    reopened = _resume(_optimizer(), store)
    outcome = reopened.reconcile(store, "e")

    assert outcome.sent == (store.bindings[0]["binding_id"],)
    assert study.tell_calls == 1
    assert study.trials[0].state == "COMPLETE"
    assert study.trials[0].value == 0.85
    assert store.get_feedback_intent(store.bindings[0]["binding_id"]).state == "TOLD"


def test_reconcile_holds_mismatch_without_resending(module) -> None:
    store = FakeBindingStore()
    optimizer = _resume(_optimizer(), store)
    proposal = optimizer.ask(_parent(), {})
    optimizer.attach_trial_binding(
        experiment_id="e",
        request_id="k",
        trial_id="t",
        candidate_hash="c" * 64,
        proposal=proposal,
    )
    optimizer.tell(proposal, _report(quality=0.85))
    study = module.studies["harness-e"]
    # Contradiction: the upstream shows a different value than the intent.
    study.trials[0].value = 0.5

    reopened = _resume(_optimizer(), store)
    outcome = reopened.reconcile(store, "e")

    assert outcome.held == (store.bindings[0]["binding_id"],)
    assert outcome.held_candidate_hashes == frozenset({"c" * 64})
    assert study.tell_calls == 1  # never resent
    assert (
        store.get_feedback_intent(store.bindings[0]["binding_id"]).state == "RECONCILE"
    )
    assert store.list_trial_bindings("e")[0].state == "RECONCILE"
    assert outcome.best_candidate_hash is None


def test_reconcile_holds_unmatched_binding_and_orphan_trial(module) -> None:
    store = FakeBindingStore()
    optimizer = _resume(_optimizer(), store)
    proposal = optimizer.ask(_parent(), {})
    optimizer.attach_trial_binding(
        experiment_id="e",
        request_id="k",
        trial_id="t",
        candidate_hash="c" * 64,
        proposal=proposal,
    )
    study = module.studies["harness-e"]
    # The bound upstream trial disappeared; an orphan trial appeared.
    study.trials.clear()
    orphan = FakeTrial(9)
    study.trials.append(orphan)

    reopened = _resume(_optimizer(), store)
    outcome = reopened.reconcile(store, "e")

    assert outcome.held == (store.bindings[0]["binding_id"],)
    assert outcome.orphan_upstream_numbers == (9,)
    assert study.tell_calls == 0
    assert store.list_trial_bindings("e")[0].state == "RECONCILE"


def test_reconcile_leaves_unconfirmed_execution_waiting(module) -> None:
    store = FakeBindingStore()
    optimizer = _resume(_optimizer(), store)
    optimizer.ask(_parent(), {})
    # No intent, upstream still RUNNING: the execution path owns this trial.

    reopened = _resume(_optimizer(), store)
    outcome = reopened.reconcile(store, "e")

    assert outcome.told == () and outcome.sent == () and outcome.held == ()
    assert store.list_trial_bindings("e")[0].state == "ASK_PENDING"
    assert module.studies["harness-e"].tell_calls == 0
