import importlib

import pytest

from optimizer_platform.contracts.candidate import CandidateVersion
from optimizer_platform.contracts.evaluation import EvaluationReport


class _Trial:
    def __init__(self):
        self.calls = []

    def suggest_categorical(self, name, choices):
        self.calls.append(("categorical", name, tuple(choices)))
        return choices[-1]

    def suggest_float(self, name, low, high):
        self.calls.append(("float", name, low, high))
        return high

    def suggest_int(self, name, low, high):
        self.calls.append(("int", name, low, high))
        return high


class _Study:
    def __init__(self):
        self.trial = _Trial()
        self.told = []
        self.ask_count = 0

    def ask(self):
        self.ask_count += 1
        return self.trial

    def tell(self, trial, value):
        self.told.append((trial, value))


def _parent():
    return CandidateVersion(config={"model_ref": "base", "prompt_ref": "p"})


def test_optuna_ask_maps_search_space_to_a_common_candidate_proposal():
    module = importlib.import_module(
        "optimizer_platform.integrations.optimizers.optuna"
    )
    ports = importlib.import_module("optimizer_platform.contracts.ports")
    study = _Study()
    optimizer = module.OptunaOptimizer(
        study,
        search_space={
            "model_ref": {"type": "categorical", "choices": ["a", "b"]},
        },
    )

    proposal = optimizer.ask(_parent(), {})

    assert isinstance(optimizer, ports.Optimizer)
    assert optimizer.name() == "optuna"
    assert proposal.optimizer_source == "optuna"
    assert proposal.parent_hash == _parent().hash
    assert proposal.to_payload() == {"model_ref": "b"}
    assert proposal.changed_fields == ("model_ref",)
    assert proposal.cost_breakdown.has_unknown()
    assert study.trial.calls == [
        ("categorical", "model_ref", ("a", "b"))
    ]


def test_optuna_tell_requires_finite_quality_and_reports_to_the_same_trial():
    module = importlib.import_module(
        "optimizer_platform.integrations.optimizers.optuna"
    )
    study = _Study()
    optimizer = module.OptunaOptimizer(
        study,
        search_space={
            "model_ref": {"type": "categorical", "choices": ["a", "b"]}
        },
    )
    proposal = optimizer.ask(_parent(), {})

    optimizer.tell(proposal, EvaluationReport(quality=0.75, gate_status="PASS"))

    assert study.told == [(study.trial, 0.75)]
    with pytest.raises(ValueError, match="quality"):
        optimizer.tell(proposal, EvaluationReport(gate_status="INCONCLUSIVE"))
    assert len(study.told) == 1


def test_optuna_supports_explicit_float_and_int_search_space_entries():
    module = importlib.import_module(
        "optimizer_platform.integrations.optimizers.optuna"
    )
    study = _Study()
    optimizer = module.OptunaOptimizer(
        study,
        search_space={
            "reasoning_policy": {"type": "float", "low": 0.1, "high": 0.9},
            "retry_policy": {"type": "int", "low": 1, "high": 3},
        },
    )

    proposal = optimizer.ask(_parent(), {})

    assert proposal.to_payload() == {"reasoning_policy": 0.9, "retry_policy": 3}
    assert study.trial.calls == [
        ("float", "reasoning_policy", 0.1, 0.9),
        ("int", "retry_policy", 1, 3),
    ]


def test_optuna_rejects_protected_context_before_asking_the_study():
    module = importlib.import_module(
        "optimizer_platform.integrations.optimizers.optuna"
    )
    study = _Study()
    optimizer = module.OptunaOptimizer(
        study,
        search_space={
            "model_ref": {"type": "categorical", "choices": ["a", "b"]}
        },
    )

    with pytest.raises(ValueError, match="protected"):
        optimizer.ask(_parent(), {"hidden_tests": ["secret"]})
    assert study.ask_count == 0
