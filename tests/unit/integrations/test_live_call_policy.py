from __future__ import annotations

from typing import Any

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


@pytest.mark.parametrize(
    ("config", "message"),
    [
        # live_call_policy.py:33 — from_mapping rejects non-Mapping input.
        pytest.param(["endpoint"], "must be a mapping", id="not_a_mapping"),
        # live_call_policy.py:46 — unknown field names are rejected before construction.
        pytest.param(
            {**_opt_in(), "endpoint_typo": "https://api.example.com/v1"},
            "unknown live call policy fields",
            id="unknown_field",
        ),
        # live_call_policy.py:52 — opt-in settings require an endpoint string.
        pytest.param(
            {**_opt_in(), "endpoint": None},
            "requires an endpoint",
            id="missing_endpoint",
        ),
        # live_call_policy.py:64 — external opt-in must not target a loopback host.
        pytest.param(
            {**_opt_in(), "endpoint": "https://127.0.0.1/v1"},
            "non-loopback endpoint",
            id="external_loopback_endpoint",
        ),
        # live_call_policy.py:70 — model reference must carry a fixed revision after "@".
        # The message is shared with live_call_policy.py:78, so match pins the shared text.
        pytest.param(
            {**_opt_in(), "model_ref": "model-without-revision"},
            "fixed model reference",
            id="model_ref_without_revision",
        ),
        # live_call_policy.py:85 — opt-in flags must be real booleans.
        pytest.param(
            {**_opt_in(), "allow_external": "yes"},
            "flags must be boolean",
            id="non_boolean_flag",
        ),
        # live_call_policy.py:95 — endpoint settings without an explicit opt-in flag.
        pytest.param(
            {"endpoint": "https://api.example.com/v1"},
            "explicit opt-in flags",
            id="settings_without_opt_in_endpoint",
        ),
        # live_call_policy.py:95 — budget settings without an explicit opt-in flag.
        pytest.param(
            {"budget_micro_usd": 5},
            "explicit opt-in flags",
            id="settings_without_opt_in_budget",
        ),
        # live_call_policy.py:116 — external opt-in requires a credential environment name.
        pytest.param(
            {k: v for k, v in _opt_in().items() if k != "credential_env"},
            "credential environment name",
            id="external_missing_credential_env",
        ),
    ],
)
def test_live_call_policy_rejects_unsafe_boundary(
    config: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        LiveCallPolicy.from_mapping(config).validate()
