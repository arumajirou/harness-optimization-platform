import pytest

from optimizer_platform.contracts.candidate import CandidateVersion
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.integrations.fakes import FakeOptimizerA, FakeOptimizerB


def _parent() -> CandidateVersion:
    return CandidateVersion(config={"model_ref": "base", "prompt_ref": "p"})


def test_fake_optimizer_a_uses_controlled_feedback():
    optimizer = FakeOptimizerA(
        options=[{"prompt_ref": "p-low"}, {"prompt_ref": "p-high"}],
        feedback=[0.1, 0.9],
    )
    proposal = optimizer.ask(_parent(), {})
    assert proposal.config_diff == {"prompt_ref": "p-high"}


def test_fake_optimizer_b_uses_same_port_and_updates_from_report():
    optimizer = FakeOptimizerB(
        options=[{"reasoning_policy": {"budget": 1}}, {"reasoning_policy": {"budget": 2}}],
        feedback=[0.1, 0.2],
    )
    first = optimizer.ask(_parent(), {})
    assert first.config_diff == {"reasoning_policy": {"budget": 2}}
    optimizer.tell(first, EvaluationReport(quality=0.95, gate_status="PASS"))
    second = optimizer.ask(_parent(), {})
    assert second.config_diff == {"reasoning_policy": {"budget": 1}}


def test_fake_optimizers_do_not_expose_hidden_test_context():
    optimizer = FakeOptimizerA(options=[{"prompt_ref": "p"}], feedback=[0.5])
    with pytest.raises(ValueError):
        optimizer.ask(_parent(), {"hidden_tests": ["secret"]})
