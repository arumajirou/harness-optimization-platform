from __future__ import annotations

import pytest

from optimizer_platform.contracts.candidate import CandidateVersion
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.execution import NOT_APPLICABLE, CostBreakdown
from optimizer_platform.integrations.optimizers.optuna_adapter import OptunaOptimizer


def test_fixed_version_optuna_offline_ask_tell() -> None:
    optuna = pytest.importorskip("optuna")
    assert optuna.__version__ == "5.1.0"
    study = optuna.create_study(direction="maximize")
    cost = CostBreakdown(
        target_agent=NOT_APPLICABLE,
        candidate_generation=NOT_APPLICABLE,
        reflection=NOT_APPLICABLE,
        judge=NOT_APPLICABLE,
        retries=NOT_APPLICABLE,
        local_compute=0,
    )
    optimizer = OptunaOptimizer(study=study, low=1, high=3, cost_breakdown=cost)
    parent = CandidateVersion(config={"model_ref": "m", "prompt_ref": "p"})

    proposal = optimizer.ask(parent, {"split": "train"})
    optimizer.tell(proposal, EvaluationReport(quality=0.75, gate_status="PASS"))

    assert proposal.config_diff["reasoning_policy"]["budget"] in {1, 2, 3}
    assert len(study.trials) == 1
    assert study.trials[0].value == 0.75
    assert study.trials[0].state.name == "COMPLETE"
