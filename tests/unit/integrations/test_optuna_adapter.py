from __future__ import annotations

import pytest

from optimizer_platform.contracts.candidate import (
    CandidateVersion,
    import_candidate_config,
)
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.execution import NOT_APPLICABLE, CostBreakdown
from optimizer_platform.integrations.optimizers.optuna_adapter import OptunaOptimizer
from optimizer_platform.modules.optimization.domain import compose_candidate


class FakeTrial:
    def __init__(self, number: int) -> None:
        self.number = number
        self.params: dict[str, int | str] = {}

    def suggest_int(self, name: str, low: int, high: int) -> int:
        self.params[name] = high
        return high

    def suggest_categorical(self, name: str, choices: list[str]) -> str:
        self.params[name] = choices[0]
        return choices[0]


class FakeStudy:
    def __init__(self) -> None:
        self.ask_count = 0
        self.told: list[tuple[FakeTrial, object, object]] = []

    def ask(self):
        self.ask_count += 1
        return FakeTrial(self.ask_count - 1)

    def tell(self, trial, values=None, state=None, **kwargs) -> None:
        self.told.append((trial, values, state))


def _cost() -> CostBreakdown:
    return CostBreakdown(
        target_agent=NOT_APPLICABLE,
        candidate_generation=NOT_APPLICABLE,
        reflection=NOT_APPLICABLE,
        judge=NOT_APPLICABLE,
        retries=NOT_APPLICABLE,
        local_compute=0,
    )


def _parent() -> CandidateVersion:
    return CandidateVersion(
        config={
            "model_ref": "m",
            "prompt_ref": "p",
            "reasoning_policy": {"temperature": 0},
        }
    )


def test_optuna_ask_tell_maps_candidate_and_quality() -> None:
    study = FakeStudy()
    optimizer = OptunaOptimizer(study=study, low=1, high=4, cost_breakdown=_cost())

    proposal = optimizer.ask(_parent(), {})

    assert proposal.optimizer_source == "optuna"
    assert proposal.changed_fields == ("reasoning_policy",)
    assert proposal.config_diff["reasoning_policy"] == {"temperature": 0, "budget": 4}
    optimizer.tell(proposal, EvaluationReport(quality=0.8, gate_status="PASS"))
    assert study.told[0][1] == 0.8


def test_optuna_rejects_hidden_test_context_before_ask() -> None:
    study = FakeStudy()
    optimizer = OptunaOptimizer(study=study, cost_breakdown=_cost())

    with pytest.raises(ValueError, match="protected"):
        # The optimizer must not receive hidden test material.
        optimizer.ask(_parent(), {"hidden_tests": ["secret"]})

    assert study.ask_count == 0


def test_optuna_inconclusive_evidence_is_not_an_objective_score() -> None:
    study = FakeStudy()
    optimizer = OptunaOptimizer(study=study, cost_breakdown=_cost())
    proposal = optimizer.ask(_parent(), {})

    optimizer.tell(proposal, EvaluationReport(gate_status="INCONCLUSIVE"))

    assert getattr(study.told[0][2], "name", study.told[0][2]) == "FAIL"


def test_optuna_supports_categorical_model_ref_proposals() -> None:
    study = FakeStudy()
    optimizer = OptunaOptimizer(
        study=study,
        parameter="model_ref",
        choices=["candidate"],
        cost_breakdown=_cost(),
    )

    proposal = optimizer.ask(_parent(), {})

    assert proposal.changed_fields == ("model_ref",)
    assert proposal.config_diff == {"model_ref": "candidate"}


def test_optuna_export_config_roundtrips_complete_candidate() -> None:
    optimizer = OptunaOptimizer(study=FakeStudy(), cost_breakdown=_cost())
    parent = _parent()
    proposal = optimizer.ask(parent, {})

    restored = import_candidate_config(optimizer.export_config())

    assert restored.hash == compose_candidate(parent, proposal).hash
