import importlib

import pytest

from optimizer_platform.contracts.candidate import CandidateVersion
from optimizer_platform.contracts.evaluation import EvaluationReport

ADAPTERS = [
    ("strands_evals", "StrandsEvalsOptimizer", "strands_evals"),
    ("agent_optimizer", "AgentOptimizer", "agentopt"),
    ("auto_harness", "AutoHarnessOptimizer", "auto_harness"),
    ("aho", "AHOOptimizer", "airbnb_aho"),
    ("harness2", "Harness2Optimizer", "harness2"),
    ("gepa", "GEPAOptimizer", "gepa"),
    ("dspy", "DspyGEPOptimizer", "dspy_gepa"),
    ("cisco_fapo", "CiscoFAPOOptimizer", "cisco_fapo"),
]


class _Client:
    def __init__(self):
        self.proposals = []
        self.feedback = []

    def propose(self, parent, context):
        self.proposals.append((parent, context))
        return {"prompt_ref": "candidate"}

    def tell(self, proposal, report):
        self.feedback.append((proposal, report))


def _parent():
    return CandidateVersion(config={"model_ref": "base", "prompt_ref": "base"})


@pytest.mark.parametrize("module_name,class_name,source", ADAPTERS)
def test_remaining_optimizers_use_the_common_candidate_contract(
    module_name, class_name, source
):
    module = importlib.import_module(
        f"optimizer_platform.integrations.optimizers.{module_name}"
    )
    ports = importlib.import_module("optimizer_platform.contracts.ports")
    client = _Client()
    optimizer = getattr(module, class_name)(client)
    parent = _parent()

    proposal = optimizer.ask(parent, {})

    assert isinstance(optimizer, ports.Optimizer)
    assert optimizer.name() == source
    assert optimizer.capabilities().supported == frozenset()
    assert proposal.optimizer_source == source
    assert proposal.parent_hash == parent.hash
    assert proposal.changed_fields == ("prompt_ref",)
    assert proposal.to_payload() == {"prompt_ref": "candidate"}
    assert proposal.cost_breakdown.has_unknown()
    assert client.proposals == [(parent, {})]

    report = EvaluationReport(quality=0.5, gate_status="PASS")
    optimizer.tell(proposal, report)
    assert client.feedback == [(proposal, report)]


def test_remaining_optimizer_rejects_protected_context_before_calling_client():
    module = importlib.import_module(
        "optimizer_platform.integrations.optimizers.strands_evals"
    )
    client = _Client()
    optimizer = module.StrandsEvalsOptimizer(client)

    with pytest.raises(ValueError, match="protected"):
        optimizer.ask(_parent(), {"hidden_tests": ["secret"]})

    assert client.proposals == []


def test_remaining_optimizer_does_not_silently_discard_unsupported_feedback():
    module = importlib.import_module("optimizer_platform.integrations.optimizers.gepa")

    class ProposeOnly:
        def propose(self, parent, context):
            return {"prompt_ref": "candidate"}

    optimizer = module.GEPAOptimizer(ProposeOnly())
    proposal = optimizer.ask(_parent(), {})

    with pytest.raises(NotImplementedError, match="feedback"):
        optimizer.tell(proposal, EvaluationReport(quality=0.5))


def test_remaining_optimizer_rejects_feedback_for_another_adapters_proposal():
    module = importlib.import_module("optimizer_platform.integrations.optimizers.aho")
    client = _Client()
    optimizer = module.AHOOptimizer(client)
    proposal = optimizer.ask(_parent(), {})
    other = module.AHOOptimizer(_Client())

    with pytest.raises(ValueError, match="this optimizer"):
        other.tell(proposal, EvaluationReport(quality=0.5))

    assert client.feedback == []
