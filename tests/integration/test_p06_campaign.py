"""P06 campaign integration controls c01..c14 (real runner path, fake SDK study).

Every control drives the actual ExperimentRunner/OptunaOptimizer/SqliteStore/
IndependentVerifier application path; the Optuna SDK surface is the sanctioned
injection point (the pinned SDK is an approval-gated dependency).
"""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from optimizer_platform.bootstrap.campaign import run_campaign
from optimizer_platform.bootstrap.experiment_runner import ExperimentRunner
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.execution import NOT_APPLICABLE, CostBreakdown
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore
from optimizer_platform.integrations.evaluators.independent import IndependentVerifier
from optimizer_platform.integrations.optimizers.optuna_adapter import OptunaOptimizer
from optimizer_platform.integrations.sandboxes.local import LocalSandboxRunner

_COST = CostBreakdown(
    target_agent=250_000,
    candidate_generation=NOT_APPLICABLE,
    reflection=NOT_APPLICABLE,
    judge=NOT_APPLICABLE,
    retries=NOT_APPLICABLE,
    local_compute=NOT_APPLICABLE,
)


def _task_command() -> tuple[str, ...]:
    # base 0.1/0.1; good/good2 0.9/0.8; bad 0.0/0.0 — floor 0.5 separates PASS/FAIL.
    return (
        sys.executable,
        "-c",
        ("from pathlib import Path; model=Path('model_ref.txt').read_text().strip(); "
         "text=Path('input.txt').read_text(); "
         "score=0.1 if model == 'base' else (0.0 if model == 'bad' else (0.9 if text == '10' else 0.8)); "
         "Path('score.txt').write_text(str(score))"),
    )


class CyclicalTrial:
    def __init__(self, number: int, choice: str) -> None:
        self.number = number
        self.state = "RUNNING"
        self.value: float | None = None
        self.params: dict[str, object] = {}
        self._choice = choice

    def suggest_categorical(self, name: str, choices) -> str:
        self.params[name] = self._choice
        return self._choice


class CampaignStudy:
    """Shared ask counter so experiment e0 draws choice 0, e1 draws choice 1."""

    def __init__(self, module: "CampaignOptunaModule", name: str) -> None:
        self.name = name
        self._module = module
        self.trials: list[CyclicalTrial] = []
        self.tell_calls = 0

    def ask(self) -> CyclicalTrial:
        # Choice index derives from the experiment suffix, never a shared
        # counter: e0 draws "good", e1 "bad", e2 "good2" regardless of order.
        index = int(self.name.rsplit("-e", 1)[-1])
        choices = ["good", "bad", "good2"]
        trial = CyclicalTrial(self._module.ask_count, choices[index % len(choices)])
        self._module.ask_count += 1
        self.trials.append(trial)
        return trial

    def tell(self, trial, values=None, state=None) -> None:
        self.tell_calls += 1
        if state is not None:
            trial.state = str(getattr(state, "name", state))
            trial.value = None
        else:
            trial.state = "COMPLETE"
            trial.value = float(values) if values is not None else trial.value

    def get_trials(self, deepcopy: bool = True) -> list[CyclicalTrial]:
        return list(self.trials)


class CampaignOptunaModule:
    __version__ = "5.1.0-campaign-fake"

    def __init__(self) -> None:
        self.studies: dict[str, CampaignStudy] = {}
        self.ask_count = 0

    def create_study(self, *, study_name=None, storage=None, direction="maximize", load_if_exists=False):
        study = self.studies.setdefault(study_name, CampaignStudy(self, study_name))
        return study

    def load_study(self, *, study_name, storage):
        return self.studies[study_name]


class ScriptedRunner(LocalSandboxRunner):
    def __init__(self, *args, crash_on_call: int | None = None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.calls = 0
        self.crash_on_call = crash_on_call

    def run(self, request):
        self.calls += 1
        if self.crash_on_call is not None and self.calls == self.crash_on_call:
            raise KeyboardInterrupt
        result = super().run(request)
        target = 600_000 if request.config["model_ref"] == "base" else 300_000
        return replace(result, cost_breakdown=CostBreakdown(
            target_agent=target,
            candidate_generation=NOT_APPLICABLE,
            reflection=NOT_APPLICABLE,
            judge=NOT_APPLICABLE,
            retries=NOT_APPLICABLE,
            local_compute=NOT_APPLICABLE,
        ))


class OverrideEvaluator:
    def __init__(self, inner, first=None, raise_first=False) -> None:
        self._inner = inner
        self._first = first
        self._raise_first = raise_first
        self.calls = 0

    def evaluate(self, baseline, candidate, policy):
        self.calls += 1
        if self.calls == 1 and self._raise_first:
            raise RuntimeError("evaluator_down")
        if self.calls == 1 and self._first is not None:
            return self._first
        return self._inner.evaluate(baseline, candidate, policy)


def _build(tmp_path: Path, monkeypatch, *, budget_limit=10_000_000, crash_on_call=None,
           evaluator=None, experiments=("e0", "e1", "e2"), baseline_overrides=None):
    module = CampaignOptunaModule()
    monkeypatch.setattr(OptunaOptimizer, "_load_optuna", staticmethod(lambda: module))
    store = SqliteStore(tmp_path / "p06.sqlite")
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
    for eid in experiments:
        store.create_experiment(
            experiment_id=eid,
            baseline=(baseline_overrides or {}).get(
                eid, {"model_ref": "base", "context_policy": {"max_chars": 2}}
            ),
            candidate={"model_ref": "good", "context_policy": {"max_chars": 2}},
            budget_limit=budget_limit,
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
    optimizer = OptunaOptimizer(
        parameter="model_ref",
        choices=["good", "bad", "good2"],
        storage="sqlite:///p06-fake.sqlite",
        cost_breakdown=_COST,
    )
    runner = ScriptedRunner(
        workspace_root,
        allowed_commands={command},
        local_compute_rate_micro_usd_per_second=1000,
        crash_on_call=crash_on_call,
    )
    return {
        "store": store,
        "module": module,
        "optimizer": optimizer,
        "runner": runner,
        "evaluator": evaluator if evaluator is not None else verifier,
        "close": store.close,
    }


@pytest.fixture()
def harness(tmp_path, monkeypatch):
    built: list[dict] = []

    def build(**kwargs):
        box = _build(tmp_path, monkeypatch, **kwargs)
        built.append(box)
        return box

    yield build
    for box in built:
        box["close"]()


def _campaign(box, **kwargs):
    return run_campaign(
        box["store"],
        experiment_ids=tuple(kwargs.pop("experiment_ids", ("e0", "e1"))),
        runner=box["runner"],
        evaluator=box["evaluator"],
        optimizer=box["optimizer"],
        **kwargs,
    )


# c01 candidate generation: the optimizer proposes a distinct candidate hash.
def test_c01_candidate_generation(harness) -> None:
    box = harness()
    outcome = _campaign(box, experiment_ids=("e0",))
    assert outcome.records[0].result is not None
    assert outcome.records[0].result.candidate_hash != box["store"].get_experiment("e0")["baseline_hash"]
    assert box["module"].ask_count == 1


# c02 invalid parameter surface is rejected at construction.
def test_c02_invalid_parameter_rejected() -> None:
    with pytest.raises(ValueError):
        OptunaOptimizer(parameter="bogus")


# c03 budget exhaustion stops the campaign without promotion.
def test_c03_budget_exhaustion(harness) -> None:
    box = harness(budget_limit=100)
    outcome = _campaign(box)
    # The baseline reservation cannot fit the limit: the run holds as
    # inconclusive and nothing promotes or settles.
    assert outcome.records[0].result is not None
    assert outcome.records[0].result.gate_status == "INCONCLUSIVE"
    assert box["store"].active() is None
    assert box["store"].budget_snapshot("e0")["settled_total"] == 0


# c04 experiment execution produces a gate report through the real runner.
def test_c04_experiment_execution(harness) -> None:
    box = harness()
    outcome = _campaign(box, experiment_ids=("e0",))
    assert outcome.records[0].result.gate_status == "PASS"


# c05 benchmark results are ingested: durable evaluation exists for the candidate.
def test_c05_benchmark_ingestion(harness) -> None:
    box = harness()
    _campaign(box, experiment_ids=("e0",))
    trials = box["store"].list_trials("e0")
    report = box["store"].get_evaluation("e0", trials[-1]["candidate_hash"])
    assert report is not None and report.gate_status == "PASS"


# c06 evaluation failure is recorded and scheduling continues.
def test_c06_evaluation_failure(harness) -> None:
    box = harness()
    box["evaluator"] = OverrideEvaluator(box["evaluator"], raise_first=True)
    outcome = _campaign(box)
    assert outcome.records[0].error == "RuntimeError"
    assert outcome.records[1].result is not None
    assert box["store"].active() is None


# c07 non-inferiority rejection: a worse candidate never promotes.
def test_c07_noninferiority_rejection(harness) -> None:
    box = harness()
    outcome = _campaign(box, experiment_ids=("e1",))
    assert outcome.records[0].result.gate_status in {"FAIL", "REJECT", "INCONCLUSIVE"}
    assert box["store"].active() is None


# c08 successful promotion activates the candidate.
def test_c08_successful_promotion(harness) -> None:
    box = harness()
    outcome = _campaign(box, experiment_ids=("e0",))
    assert outcome.promoted_hash == outcome.records[0].result.candidate_hash
    assert box["store"].active() == outcome.promoted_hash


# c09 failed promotion: a PASS report with foreign identity cannot activate.
def test_c09_failed_promotion(harness) -> None:
    bad_report = EvaluationReport(gate_status="PASS", reasons=(), candidate_hash="f" * 64)
    box = harness()
    box["evaluator"] = OverrideEvaluator(box["evaluator"], first=bad_report)
    outcome = _campaign(box, experiment_ids=("e0",))
    assert outcome.records[0].error is not None
    assert box["store"].active() is None


# c10 rollback returns the deployment to its previous state.
def test_c10_rollback(harness) -> None:
    box = harness(
        baseline_overrides={
            "e2": {"model_ref": "base", "context_policy": {"max_chars": 3}}
        }
    )

    def factory(eid):
        opt = OptunaOptimizer(
            parameter="model_ref",
            choices=["good", "bad", "good2"],
            storage="sqlite:///p06-fake.sqlite",
            cost_breakdown=_COST,
        )
        opt.resume_study(box["store"], eid)
        return opt

    _campaign(box, experiment_ids=("e0", "e2"), make_optimizer=factory)
    promoted = box["store"].active()
    assert promoted is not None
    box["store"].rollback()
    assert box["store"].active() != promoted


# c11 duplicate submission reuses the durable trial without a new ask.
def test_c11_duplicate_submission(harness) -> None:
    box = harness()
    first = _campaign(box, experiment_ids=("e0",))
    calls_after_first = box["runner"].calls
    second = _campaign(box, experiment_ids=("e0",))
    assert second.records[0].result.candidate_hash == first.records[0].result.candidate_hash
    assert box["runner"].calls == calls_after_first
    assert box["module"].ask_count == 1
    assert len(box["store"].list_trials("e0")) == 1


# c12 checkpoint restoration: a crash mid-candidate resumes without a new ask.
def test_c12_checkpoint_restoration(harness) -> None:
    box = harness(crash_on_call=3)
    box["optimizer"].resume_study(box["store"], "e0")
    with pytest.raises(KeyboardInterrupt):
        ExperimentRunner(
            store=box["store"],
            runner=box["runner"],
            evaluator=box["evaluator"],
            optimizer=box["optimizer"],
        ).run_executable("e0")
    box["runner"] = ScriptedRunner(
        box["runner"].workspace_root if hasattr(box["runner"], "workspace_root") else Path("."),
        allowed_commands=set(),
    )
    outcome = _campaign(box, experiment_ids=("e0",))
    assert outcome.records[0].result.resumed is True
    assert box["module"].ask_count == 1


# c13 interrupted execution leaves no duplicate side effects on resume.
def test_c13_interrupted_execution(harness) -> None:
    box = harness(crash_on_call=3)
    box["optimizer"].resume_study(box["store"], "e0")
    with pytest.raises(KeyboardInterrupt):
        ExperimentRunner(
            store=box["store"],
            runner=box["runner"],
            evaluator=box["evaluator"],
            optimizer=box["optimizer"],
        ).run_executable("e0")
    trials = box["store"].list_trials("e0")
    assert len(trials) == 1
    assert box["module"].ask_count == 1


# c14 reproducibility: identical specs and seed produce identical outcomes.
def test_c14_reproducibility(harness, tmp_path_factory) -> None:
    first = harness()
    outcome_a = _campaign(first)
    second_box = _build(tmp_path_factory.mktemp("repro"), __import__("pytest").MonkeyPatch(), experiments=("e0", "e1"))
    outcome_b = _campaign(second_box)
    assert [r.result.gate_status if r.result else r.error for r in outcome_a.records] == [
        r.result.gate_status if r.result else r.error for r in outcome_b.records
    ]
    assert [r.result.candidate_hash if r.result else None for r in outcome_a.records] == [
        r.result.candidate_hash if r.result else None for r in outcome_b.records
    ]
    second_box["close"]()