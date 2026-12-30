import pytest

from optimizer_platform.contracts.candidate import (
    CandidateProposal,
    CandidateVersion,
    ProposalRejected,
)
from optimizer_platform.modules.optimization.domain import compose_candidate


def test_composed_candidate_has_new_full_config_hash_and_parent_lineage():
    parent = CandidateVersion(
        config={"model_ref": "m", "prompt_ref": "p", "retry_policy": {"max": 1}}
    )
    proposal = CandidateProposal(
        optimizer_source="fake",
        parent_hash=parent.hash,
        changed_fields=("prompt_ref",),
        config_diff={"prompt_ref": "p2"},
    )
    composed = compose_candidate(parent, proposal)
    assert composed.parent_hash == parent.hash
    assert composed.hash != parent.hash
    assert composed.to_payload() == {
        "model_ref": "m",
        "prompt_ref": "p2",
        "retry_policy": {"max": 1},
    }


def test_candidate_config_is_recursively_immutable():
    config = {"model_ref": "m", "reasoning_policy": {"budget": 1}}
    version = CandidateVersion(config=config)
    config["reasoning_policy"]["budget"] = 99
    assert version.to_payload()["reasoning_policy"]["budget"] == 1
    with pytest.raises(TypeError):
        version.config["reasoning_policy"]["budget"] = 2


def test_composition_rejects_protected_or_stale_parent_changes():
    parent = CandidateVersion(config={"model_ref": "m"})
    with pytest.raises(ProposalRejected):
        CandidateProposal(
            optimizer_source="fake",
            parent_hash=parent.hash,
            changed_fields=("quality_floor",),
            config_diff={"quality_floor": 0.1},
        )
    proposal = CandidateProposal(
        optimizer_source="fake",
        parent_hash="0" * 64,
        changed_fields=("prompt_ref",),
        config_diff={"prompt_ref": "p2"},
    )
    with pytest.raises(ValueError):
        compose_candidate(parent, proposal)
