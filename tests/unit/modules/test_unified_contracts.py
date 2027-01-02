import pytest

from optimizer_platform.contracts.candidate import CandidateProposal, CandidateVersion
from optimizer_platform.contracts.capabilities import (
    CAP_COST_REPORTING,
    AdapterCapabilities,
    UnsupportedCapability,
)
from optimizer_platform.contracts.ports import (
    BudgetAccounting,
    CandidateRegistry,
    Evaluator,
    EventStore,
    HarnessRunner,
    ModelBackend,
    Optimizer,
    Sandbox,
    TelemetrySink,
    TrainingPort,
)


def test_canonical_ports_are_runtime_checkable():
    assert all(
        isinstance(port, type)
        for port in (
            HarnessRunner,
            Optimizer,
            Evaluator,
            ModelBackend,
            CandidateRegistry,
            BudgetAccounting,
            EventStore,
            Sandbox,
            TelemetrySink,
            TrainingPort,
        )
    )


def test_candidate_version_verifies_complete_config_hash():
    config = {"model_ref": "m", "prompt_ref": "p", "reasoning_policy": {"budget": 2}}
    version = CandidateVersion(config=config)
    assert version.content_hash
    assert version.to_payload() == config
    with pytest.raises(ValueError):
        CandidateVersion(content_hash="0" * 64, config=config)


def test_proposal_rejects_unsupported_required_capability():
    proposal = CandidateProposal(
        optimizer_source="fake",
        parent_hash="p" * 64,
        changed_fields=("model_ref",),
        config_diff={"model_ref": "new"},
        required_capabilities=frozenset({CAP_COST_REPORTING}),
    )
    with pytest.raises(UnsupportedCapability):
        proposal.require_capabilities(AdapterCapabilities())
