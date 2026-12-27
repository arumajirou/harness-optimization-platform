from __future__ import annotations

import importlib

import pytest

from optimizer_platform.contracts.candidate import (
    CandidateProposal,
    CandidateVersion,
    ProposalRejected,
)


def _harness_module():
    return importlib.import_module("optimizer_platform.contracts.harness")


def test_candidate_proposal_validates_additional_verifiers() -> None:
    with pytest.raises(ProposalRejected):
        CandidateProposal(
            optimizer_source="test",
            parent_hash="p" * 64,
            changed_fields=("additional_verifiers",),
            config_diff={"additional_verifiers": "not-a-list"},
        )


def test_optuna_proposal_rejects_non_numeric_search_space_value() -> None:
    with pytest.raises(ProposalRejected):
        CandidateProposal(
            optimizer_source="optuna",
            parent_hash="p" * 64,
            changed_fields=("retry_policy",),
            config_diff={"retry_policy": "not-numeric"},
        )


def test_harness_surfaces_are_editable_but_mandatory_policy_is_protected() -> None:
    proposal = CandidateProposal(
        optimizer_source="test",
        parent_hash="p" * 64,
        changed_fields=("task_decomposition", "verification_order", "security_controls"),
        config_diff={
            "task_decomposition": {"max_subtasks": 2},
            "verification_order": ["lint", "pytest"],
            "security_controls": ["secret_redaction"],
        },
    )

    assert proposal.changed_fields == (
        "task_decomposition",
        "verification_order",
        "security_controls",
    )
    for field in ("verification_policy", "security_policy", "quality_floor"):
        with pytest.raises(ProposalRejected):
            CandidateProposal(
                optimizer_source="test",
                parent_hash="p" * 64,
                changed_fields=(field,),
                config_diff={field: {}},
            )


def test_harness_config_rejects_unsafe_memory_audit_and_security_settings() -> None:
    validate = _harness_module().validate_harness_config

    with pytest.raises(ValueError, match="test split"):
        validate({"memory_policy": {"enabled": True, "allowed_splits": ["test"]}})
    with pytest.raises(ValueError, match="redaction"):
        validate({"audit_policy": {"redaction": False}})
    with pytest.raises(ValueError, match="weakening"):
        validate({"security_controls": ["disable_secret_protection"]})
    with pytest.raises(ValueError, match="mandatory"):
        validate({"verification_policy": {"skip_mandatory": True}})


def test_adapter_descriptor_and_cost_observation_validate_state() -> None:
    harness = _harness_module()
    descriptor = harness.AdapterDescriptor(
        id="optuna",
        source_url="https://github.com/optuna/optuna",
        revision="aee308aaee8ef65e32143158d1acdddaa85ff950",
        license_status="verified",
        capabilities=frozenset({"config_export"}),
        integration_stage="I2",
    )

    assert descriptor.to_dict()["integration_stage"] == "I2"
    with pytest.raises(ValueError):
        harness.AdapterDescriptor(
            id="bad",
            source_url="https://example.com",
            revision="main",
            license_status="unverified",
            capabilities=frozenset(),
            integration_stage="I9",
        )
    unknown = harness.CostObservation(category="target_agent", status="UNKNOWN")
    assert unknown.amount_micro_usd is None
    with pytest.raises(ValueError):
        harness.CostObservation(category="target_agent", status="MEASURED")
    with pytest.raises(ValueError):
        harness.CostObservation(
            category="target_agent", status="NOT_APPLICABLE", amount_micro_usd=0
        )


def test_complete_harness_config_hash_is_stable_and_export_roundtrips() -> None:
    first = CandidateVersion(
        config={"task_decomposition": {"max_subtasks": 2, "order": [1, 0]}}
    )
    second = CandidateVersion(
        config={"task_decomposition": {"order": [1, 0], "max_subtasks": 2}}
    )

    assert first.hash == second.hash
    candidate = importlib.import_module("optimizer_platform.contracts.candidate")
    payload = candidate.export_candidate_config(first)
    assert candidate.import_candidate_config(payload).hash == first.hash
    with pytest.raises(ValueError, match="hash mismatch"):
        candidate.import_candidate_config(payload, expected_hash="0" * 64)


def test_mdd_harness_and_evidence_dtos_validate_and_roundtrip() -> None:
    harness = _harness_module()
    config = harness.HarnessConfig(
        config={"model_ref": "m", "context_policy": {"max_chars": 100}}
    )
    assert config.to_payload()["schema_version"] == 1

    manifest = harness.EvidenceManifest(
        task_id="t1",
        task_revision="r1",
        split="validation",
        environment_digest="env-1",
        verifier_revision="verifier-1",
        artifact_digest="artifact-1",
        execution_hash="execution-1",
        success=True,
    )
    assert manifest.to_dict()["task_id"] == "t1"

    promotion = harness.PromotionEvidence(
        candidate_hash="c" * 64,
        evaluation_id="evaluation-1",
        policy_version="policy-1",
        split_version="validation-1",
        baseline_hash="b" * 64,
        expected_generation=2,
    )
    assert promotion.expected_generation == 2
    with pytest.raises(ValueError):
        harness.EvidenceManifest(
            task_id="t1",
            task_revision="r1",
            split="validation",
            environment_digest="env-1",
            verifier_revision="verifier-1",
            artifact_digest="artifact-1",
            execution_hash="execution-1",
            success="yes",
        )
