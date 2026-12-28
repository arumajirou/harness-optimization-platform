"""F02 fake-path integration: crash at an ask/tell/adoption boundary, resume.

System-python job with a fake SDK study surface (the pinned-SDK two-process
job lives in test_optuna_reconciliation_real_sdk.py).  Each boundary stops
the run with a KeyboardInterrupt at the given point, rebuilds the same
experiment, and checks the MDD post-conditions: confirmed results are
reused, the best TOLD trial is confirmed under a fresh evaluation ID, and
promotion happens only on a passing confirmation gate plus generation CAS.
Counterexamples (unmatched trial, unknown cost, result mismatch, failed
top-1) must hold for reconciliation instead of promoting.

Per-failure-point evidence (ask/tell/billing/evaluation counts and the
hashes around promotion) is collected; set F02_EVIDENCE_PATH to a file to
dump it for the run record.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from optimizer_platform.bootstrap.experiment_runner import ExperimentRunner
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.execution import NOT_APPLICABLE, CostBreakdown
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore
from optimizer_platform.integrations.evaluators.independent import IndependentVerifier
from optimizer_platform.integrations.optimizers.optuna_adapter import OptunaOptimizer
from optimizer_platform.integrations.sandboxes.local import LocalSandboxRunner

_EVIDENCE: list[dict] = []

_COST_KNOWN = CostBreakdown(
    target_agent=250_000,
    candidate_generation=NOT_APPLICABLE,
    reflection=NOT_APPLICABLE,
    judge=NOT_APPLICABLE,
    retries=NOT_APPLICABLE,
    local_compute=NOT_APPLICABLE,
)
_COST_UNKNOWN = CostBreakdown()


def _cost(target: int) -> CostBreakdown:
    return CostBreakdown(
        target_agent=target,
        candidate_generation=NOT_APPLICABLE,
        reflection=NOT_APPLICABLE,
        judge=NOT_APPLICABLE,
        retries=NOT_APPLICABLE,
        local_compute=NOT_APPLICABLE,
    )


class ScriptedRunner(LocalSandboxRunner):
    """Deterministic local runner with a crash point and per-side costs."""

    def __init__(self, *args, crash_on_call: int | None = None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.calls = 0
        self.crash_on_call = crash_on_call

    def run(self, request):
        self.calls += 1
        if self.crash_on_call is not None and self.calls == self.crash_on_call:
            raise KeyboardInterrupt
        result = super().run(request)
        target = (600_000 if request.config["model_ref"] == "base" else 500_000) // 2
        return replace(result, cost_breakdown=_cost(target))


class CountingBudget:
    def __init__(self, inner: SqliteStore) -> None:
        self._inner = inner
        self.settle_calls = 0
        self.hold_calls = 0

    def reserve(self, experiment_id: str, amount_micro_usd: int) -> str:
        return self._inner.reserve(experiment_id, amount_micro_usd)

    def settle(self, reservation_id: str, actual_micro_usd, experiment_id=None) -> None:
        self.settle_calls += 1
        return self._inner.settle(reservation_id, actual_micro_usd, experiment_id)

    def hold_unknown(self, reservation_id: str, reason: str = "unknown_billing") -> None:
        self.hold_calls += 1
        return self._inner.hold_unknown(reservation_id, reason)

    def snapshot(self, experiment_id: str) -> dict:
        return self._inner.snapshot(experiment_id)


class CountingEvaluator:
    def __init__(self, inner, overrides=None) -> None:
        self._inner = inner
        self.calls = 0
        self._overrides = list(overrides or [])

    def evaluate(self, baseline, candidate, policy):
        self.calls += 1
        if len(self._overrides) >= self.calls:
            return self._overrides[self.calls - 1]
        return self._inner.evaluate(baseline, candidate, policy)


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

    def create_study(self, *, study_name=None, storage=None, direction="maximize", load_if_exists=False):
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


def _task_command() -> tuple[str, ...]:
    # Per-task scores give the paired gate a non-zero difference variance:
    # base 0.1/0.1 vs candidate 0.9/0.8 (differences 0.8/0.7), floor 0.5.
    return (
        sys.executable,
        "-c",
        ("from pathlib import Path; model=Path('model_ref.txt').read_text().strip(); "
        "text=Path('input.txt').read_text(); "
        "score=0.1 if model == 'base' else (0.9 if text == '10' else 0.8); "
        "Path('score.txt').write_text(str(score))"),
    )


def _build(tmp_path: Path, monkeypatch, *, cost_breakdown=_COST_KNOWN, crash_on_call=None, raise_on_tell=False):
    module = FakeOptunaModule()
    monkeypatch.setattr(OptunaOptimizer, "_load_optuna", staticmethod(lambda: module))
    store = SqliteStore(tmp_path / "platform.sqlite")
    command = _task_command()
    tasks: list[dict[str, Any]] = [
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
    store.create_experiment(
        experiment_id="e",
        baseline={"model_ref": "base", "context_policy": {"max_chars": 2}},
        candidate={"model_ref": "candidate", "context_policy": {"max_chars": 2}},
        budget_limit=10_000_000,
        quality_floor=0.5,
        tolerance=0.0,
        min_samples=2,
        baseline_quality=1.0,
        candidate_quality=1.0,
        details={
            "execution_mode": "executable",
            "tasks": tasks,
            "task_revision": "r1",
            "environment_revision": "env-1",
            "verifier_revision": "verifier-1",
            "optimizer_enabled": True,
            "optimizer_source": "optuna",
            "reservation_micro_usd": 1_000_000,
            "baseline_reservation_micro_usd": 1_000_000,
            "cost_known": True,
        },
    )
    workspace_root = tmp_path / "workspaces"
    verifier_command = (
        sys.executable,
        "-c",
        ("import json; from pathlib import Path; score=float(Path('score.txt').read_text()); "
        "print(json.dumps({'score': score, 'success': True}))"),
    )
    verifier = IndependentVerifier(
        verifiers={"score": verifier_command},
        task_registry={
            (task["task_id"], "r1"): {
                "verifier_ref": "score",
                "split": "validation",
                "environment_digest": "env-1",
                "verifier_revision": "verifier-1",
            }
            for task in tasks
        },
        workspace_root=workspace_root,
        timeout_seconds=5,
    )

    first_optimizer = OptunaOptimizer(
        parameter="model_ref",
        choices=["candidate"],
        storage="sqlite:///fake-optuna.sqlite",
        cost_breakdown=cost_breakdown,
    )
    first_optimizer.resume_study(store, "e")
    study = module.studies["harness-e"]
    if raise_on_tell:
        original_tell = study.tell

        def telling(item, values=None, state=None):
            original_tell(item, values=values, state=state)
            raise KeyboardInterrupt

        # debt3 allowlist: test double replaces the fake study's tell method;
        # the runtime assignment is unchanged.
        study.tell = telling  # type: ignore[method-assign]

    def make_app(*, crash=None, evaluator=None):
        optimizer = OptunaOptimizer(
            parameter="model_ref",
            choices=["candidate"],
            storage="sqlite:///fake-optuna.sqlite",
            cost_breakdown=cost_breakdown,
        )
        optimizer.resume_study(store, "e")
        runner = ScriptedRunner(
            workspace_root,
            allowed_commands={command},
            local_compute_rate_micro_usd_per_second=1000,
            crash_on_call=crash,
        )
        return ExperimentRunner(
            store=store,
            runner=runner,
            evaluator=evaluator if evaluator is not None else CountingEvaluator(verifier),
            optimizer=optimizer,
            budget=CountingBudget(store),
            registry=store,
            events=store,
        )

    return {
        "store": store,
        "study": study,
        "module": module,
        "first_app": make_app(crash=crash_on_call),
        "make_app": make_app,
        "close": store.close,
    }


@pytest.fixture()
def harness(tmp_path, monkeypatch, request):
    built: list[dict] = []

    def build(**kwargs):
        box = _build(tmp_path, monkeypatch, **kwargs)
        built.append(box)
        return box

    request.addfinalizer(lambda: [box["close"]() for box in built])
    return build


@pytest.fixture()
def evidence(request):
    box: dict = {}
    yield box
    _EVIDENCE.append({"test": request.node.name, **box})


@pytest.fixture(scope="session", autouse=True)
def _dump_evidence():
    yield
    path = os.environ.get("F02_EVIDENCE_PATH")
    if path:
        Path(path).write_text(json.dumps(_EVIDENCE, indent=2, default=str))


def _binding(store: SqliteStore, experiment_id: str = "e"):
    rows = store.list_trial_bindings(experiment_id)
    return rows[0] if rows else None


def _snapshot(h: dict, evidence: dict, *, boundary: str) -> dict:
    store = h["store"]
    study = h["study"]
    binding = _binding(store)
    intent = store.get_feedback_intent(binding.binding_id) if binding else None
    evidence.update(
        {
            "boundary": boundary,
            "ask_count": study.ask_count,
            "tell_calls": study.tell_calls,
            "binding_state": binding.state if binding else None,
            "intent_state": intent.state if intent else None,
            "intent_value": intent.value if intent else None,
            "confirmations": store.list_confirmation_evaluations("e"),
            "active_hash": store.active(),
            "generation": store.load_deployment().generation,
            "settled_total": store.budget_snapshot("e")["settled_total"],
            "open_reservations": store.budget_snapshot("e").get("open_reservations", []),
        }
    )
    return evidence


# --- boundary 1: stop after ask -------------------------------------------------


def test_post_ask_crash_resume_holds_without_duplicate_ask(harness, evidence) -> None:
    h = harness(crash_on_call=3)  # baseline t10/t11, crash on the first candidate task
    with pytest.raises(KeyboardInterrupt):
        h["first_app"].run_executable("e")
    _snapshot(h, evidence, boundary="post_ask")
    evidence["first_run_settle_calls"] = h["first_app"].budget.settle_calls
    assert evidence["binding_state"] == "PROPOSED"
    assert evidence["intent_state"] is None
    assert h["study"].ask_count == 1

    resumed = h["make_app"]()
    result = resumed.run_executable("e")
    _snapshot(h, evidence, boundary="post_ask_resumed")

    assert result.gate_status == "INCONCLUSIVE"
    assert result.reasons == ("execution_reconciliation_required",)
    assert result.resumed is True
    assert result.promoted is False
    # Resume alone adds nothing: no new ask, no notification, no settlement.
    assert h["study"].ask_count == 1
    assert h["study"].tell_calls == 0
    assert resumed.runner.calls == 0
    assert evidence["settled_total"] == 600_000  # baseline only, never re-settled
    assert len(evidence["open_reservations"]) == 1  # the candidate reservation stays held
    assert evidence["confirmations"] == []
    assert evidence["binding_state"] == "PROPOSED"


# --- boundary 2: stop right after tell ------------------------------------------


def test_post_tell_crash_resume_reconciles_and_promotes_once(harness, evidence) -> None:
    h = harness(raise_on_tell=True)
    with pytest.raises(KeyboardInterrupt):
        h["first_app"].run_executable("e")
    _snapshot(h, evidence, boundary="post_tell")
    assert evidence["binding_state"] == "TELL_PENDING"
    assert evidence["intent_state"] == "TELL_PENDING"
    assert evidence["intent_value"] == pytest.approx(0.85)
    assert evidence["active_hash"] is None  # hash before promotion
    assert h["study"].tell_calls == 1

    candidate_hash = h["store"].list_trials("e")[-1]["candidate_hash"]
    resumed = h["make_app"]()
    result = resumed.run_executable("e")
    _snapshot(h, evidence, boundary="post_tell_resumed")

    assert result.gate_status == "PASS"
    assert result.promoted is True
    assert result.candidate_hash == candidate_hash
    # The committed notification is reused as TOLD without a resend.
    assert h["study"].tell_calls == 1
    assert h["study"].ask_count == 1
    assert resumed.runner.calls == 0
    assert evidence["intent_state"] == "TOLD"
    assert evidence["binding_state"] == "TOLD"
    assert evidence["active_hash"] == candidate_hash  # hash after promotion
    assert evidence["generation"] == 1
    assert evidence["settled_total"] == 1_100_000
    assert len(evidence["confirmations"]) == 1
    confirmation = evidence["confirmations"][0]
    assert confirmation["gate_status"] == "PASS"
    assert confirmation["candidate_hash"] == candidate_hash
    assert confirmation["upstream_number"] == 0
    assert len(confirmation["evaluation_id"]) == 32  # fresh confirmation evaluation ID


# --- boundary 3: stop before adoption -------------------------------------------


def test_pre_promotion_crash_resume_promotes_with_confirmation_id(harness, evidence) -> None:
    h = harness()
    original_promote = h["store"].promote
    state = {"calls": 0}

    def crashing_promote(*args, **kwargs):
        state["calls"] += 1
        if state["calls"] == 1:
            raise KeyboardInterrupt
        return original_promote(*args, **kwargs)

    h["store"].promote = crashing_promote
    with pytest.raises(KeyboardInterrupt):
        h["first_app"].run_executable("e")
    h["store"].promote = original_promote
    _snapshot(h, evidence, boundary="pre_promotion")
    assert evidence["binding_state"] == "TOLD"
    assert evidence["intent_state"] == "TOLD"
    assert evidence["active_hash"] is None  # hash before promotion
    assert evidence["confirmations"] == []  # the first run never confirms

    candidate_hash = h["store"].list_trials("e")[-1]["candidate_hash"]
    resumed = h["make_app"]()
    result = resumed.run_executable("e")
    _snapshot(h, evidence, boundary="pre_promotion_resumed")

    assert result.gate_status == "PASS"
    assert result.promoted is True
    assert evidence["active_hash"] == candidate_hash  # hash after promotion
    assert evidence["generation"] == 1
    assert h["study"].tell_calls == 1  # no resend
    assert h["study"].ask_count == 1
    assert len(evidence["confirmations"]) == 1
    assert evidence["confirmations"][0]["evaluation_id"]
    assert resumed.runner.calls == 0


# --- counterexamples --------------------------------------------------------------


def test_unmatched_binding_holds_promotion(harness, evidence) -> None:
    h = harness(crash_on_call=3)
    with pytest.raises(KeyboardInterrupt):
        h["first_app"].run_executable("e")
    # The bound upstream trial is lost: the binding can no longer be matched.
    h["study"].trials.clear()

    resumed = h["make_app"]()
    result = resumed.run_executable("e")
    _snapshot(h, evidence, boundary="unmatched")

    assert result.promoted is False
    assert evidence["binding_state"] == "RECONCILE"
    assert h["study"].ask_count == 1
    assert h["study"].tell_calls == 0
    assert evidence["active_hash"] is None


def test_unknown_cost_holds_reservation_without_tell(harness, evidence) -> None:
    h = harness(cost_breakdown=_COST_UNKNOWN)
    result = h["first_app"].run_executable("e")
    _snapshot(h, evidence, boundary="unknown_cost")

    assert result.gate_status == "INCONCLUSIVE"
    assert "unknown_cost" in result.reasons
    assert result.promoted is False
    assert h["study"].tell_calls == 0
    assert evidence["binding_state"] == "PROPOSED"
    assert evidence["intent_state"] is None
    assert len(evidence["open_reservations"]) == 1  # the unknown-cost debt stays held
    assert evidence["settled_total"] == 600_000  # baseline only

    resumed = h["make_app"]()
    second = resumed.run_executable("e")
    _snapshot(h, evidence, boundary="unknown_cost_resumed")
    assert second.promoted is False
    assert second.gate_status == "INCONCLUSIVE"
    assert h["study"].tell_calls == 0
    assert evidence["binding_state"] == "PROPOSED"  # held, never auto-promoted


def test_result_mismatch_blocks_promotion(harness, evidence) -> None:
    h = harness()
    original_promote = h["store"].promote

    def crashing_promote(*args, **kwargs):
        raise KeyboardInterrupt

    h["store"].promote = crashing_promote
    with pytest.raises(KeyboardInterrupt):
        h["first_app"].run_executable("e")
    h["store"].promote = original_promote
    # Contradiction: the upstream shows a different value than the saved intent.
    h["study"].trials[0].value = 0.5

    resumed = h["make_app"]()
    result = resumed.run_executable("e")
    _snapshot(h, evidence, boundary="mismatch")

    assert result.promoted is False
    assert evidence["binding_state"] == "RECONCILE"
    assert evidence["intent_state"] == "RECONCILE"
    assert evidence["active_hash"] is None
    assert h["study"].tell_calls == 1  # never resent
    assert len(evidence["confirmations"]) == 1  # the check ran, promotion stayed blocked


def test_failed_confirmation_evaluation_does_not_promote_top1(harness, evidence) -> None:
    h = harness()
    original_promote = h["store"].promote

    def crashing_promote(*args, **kwargs):
        raise KeyboardInterrupt

    h["store"].promote = crashing_promote
    with pytest.raises(KeyboardInterrupt):
        h["first_app"].run_executable("e")
    h["store"].promote = original_promote
    candidate_hash = h["store"].list_trials("e")[-1]["candidate_hash"]
    # Lose the stored report so the resume must re-evaluate independently.
    db = Path(h["store"]._conn.execute("PRAGMA database_list").fetchone()[2])
    external = sqlite3.connect(db)
    external.execute("DELETE FROM evaluations WHERE experiment_id = 'e'")
    external.commit()
    external.close()

    failed_confirmation = EvaluationReport(
        gate_status="FAIL",
        reasons=("quality_floor",),
        candidate_hash=candidate_hash,
        evidence_id=f"e:{candidate_hash}:r1:1",
        task_revision="r1",
        environment_revision="env-1",
        quality=0.1,
    )
    evaluator = CountingEvaluator(None, overrides=[failed_confirmation])
    resumed = h["make_app"](evaluator=evaluator)
    result = resumed.run_executable("e")
    _snapshot(h, evidence, boundary="failed_top1")

    assert result.gate_status == "FAIL"
    assert result.promoted is False
    assert evidence["active_hash"] is None  # the search's top-1 stayed unpromoted
    assert evaluator.calls == 1  # the confirmation check ran exactly once
    assert len(evidence["confirmations"]) == 1
    assert evidence["confirmations"][0]["gate_status"] == "FAIL"
    assert h["study"].tell_calls == 1  # no resend
    assert h["study"].ask_count == 1


# --- regression: resume alone adds nothing (F01 Then) -----------------------------


def test_resume_alone_adds_nothing_after_a_clean_run(harness, evidence) -> None:
    h = harness()
    first = h["first_app"].run_executable("e")
    assert first.gate_status == "PASS"
    assert first.promoted is True
    candidate_hash = first.candidate_hash
    settled_after_first = h["store"].budget_snapshot("e")["settled_total"]
    assert settled_after_first == 1_100_000

    resumed = h["make_app"]()
    second = resumed.run_executable("e")
    _snapshot(h, evidence, boundary="clean_resume")

    assert second.gate_status == "PASS"
    assert second.resumed is True
    assert second.promoted is False  # already active: no double promotion
    assert evidence["active_hash"] == candidate_hash
    assert evidence["generation"] == 1
    assert h["study"].ask_count == 1
    assert h["study"].tell_calls == 1
    assert resumed.runner.calls == 0
    assert evidence["settled_total"] == settled_after_first
    assert evidence["binding_state"] == "TOLD"
    assert evidence["intent_state"] == "TOLD"
    assert len(evidence["confirmations"]) == 1