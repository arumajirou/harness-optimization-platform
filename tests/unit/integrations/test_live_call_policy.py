from __future__ import annotations

import pytest

from optimizer_platform.integrations.models.live_call_policy import LiveCallPolicy


def _opt_in() -> dict:
    return {
        "allow_external": True,
        "allow_model_download": False,
        "endpoint": "https://api.example.com/v1",
        "model_ref": "model@sha256:abc123",
        "budget_micro_usd": 1_000,
        "data_scope": "approved",
        "credential_env": "TEST_MODEL_API_KEY",
        "approval_ref": "operator-approval-1",
    }


def test_live_call_policy_is_validation_only() -> None:
    policy = LiveCallPolicy.from_mapping(_opt_in())
    plan = policy.validate()

    assert plan["state"] == "contract_only"
    assert plan["execution_allowed"] is False
    assert plan["live_call"] == "NOT_RUN"
    assert plan["model_download"] == "DISABLED"
    assert plan["budget_micro_usd"] == 1_000
    assert LiveCallPolicy.from_mapping({}).validate()["state"] == "disabled"


def test_live_call_policy_requires_safe_opt_in_boundaries() -> None:
    for field, value in (
        ("budget_micro_usd", 0),
        ("approval_ref", ""),
        ("data_scope", "unapproved"),
        ("credential_env", "NOT-A-VARIABLE"),
        ("model_ref", "model@latest"),
        ("endpoint", "https://user:secret@api.example.com/v1"),
    ):
        config = _opt_in()
        config[field] = value
        with pytest.raises(ValueError):
            LiveCallPolicy.from_mapping(config).validate()

    config = _opt_in()
    del config["budget_micro_usd"]
    with pytest.raises(ValueError, match="budget"):
        LiveCallPolicy.from_mapping(config).validate()


def test_live_call_policy_does_not_enable_model_download() -> None:
    config = _opt_in()
    config["allow_model_download"] = True
    plan = LiveCallPolicy.from_mapping(config).validate()
    assert plan["model_download"] == "NOT_RUN"
    assert plan["execution_allowed"] is False
