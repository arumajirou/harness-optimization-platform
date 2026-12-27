from __future__ import annotations

import json

from optimizer_platform.integrations.registry import integration_status


def test_adapter_registry_records_fixed_revisions_and_honest_stages() -> None:
    status = integration_status()
    by_id = {item["id"]: item for item in status}

    assert set(by_id) == {
        "optuna",
        "opik",
        "strands",
        "harness2",
        "autoharness",
        "airbnb-aho",
        "agent-lightning",
        "cisco-fapo",
    }
    assert all(len(item["revision"]) == 40 for item in status)
    assert all(item["revision"] not in {"main", "master"} for item in status)
    assert by_id["optuna"]["integration_stage"] == "I4"
    assert by_id["opik"]["integration_stage"] == "I2"
    for adapter_id in ("strands", "harness2", "autoharness", "airbnb-aho", "agent-lightning", "cisco-fapo"):
        assert by_id[adapter_id]["integration_stage"] == "I0"
        assert by_id[adapter_id]["blocker"]
    json.dumps(status)
