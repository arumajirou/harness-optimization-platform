from __future__ import annotations

import json

from optimizer_platform.interfaces.cli.main import main


def test_integrations_status_reports_real_and_partial_adapters(capsys) -> None:
    code = main(["integrations", "status"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    by_id = {item["id"]: item for item in payload}
    assert by_id["optuna"]["integration_stage"] == "I4"
    assert by_id["opik"]["integration_stage"] == "I2"
    assert by_id["harness2"]["integration_stage"] == "I0"
