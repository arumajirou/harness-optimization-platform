from __future__ import annotations

import json
import sys

import pytest

from optimizer_platform.contracts.candidate import (
    CandidateVersion,
    import_candidate_config,
)
from optimizer_platform.integrations.optimizers.cli_adapter import (
    CliAdapterError,
    CliOptimizerAdapter,
)
from optimizer_platform.modules.optimization.domain import compose_candidate


def _command(script: str) -> list[str]:
    return [sys.executable, "-c", script]


def _cost() -> dict:
    return {
        "target_agent": "NOT_APPLICABLE",
        "candidate_generation": "NOT_APPLICABLE",
        "reflection": "NOT_APPLICABLE",
        "judge": "NOT_APPLICABLE",
        "retries": "NOT_APPLICABLE",
        "local_compute": 0,
    }


def _proposal_script() -> str:
    return (
        "import json,sys; request=json.load(sys.stdin); "
        "assert 'hidden_tests' not in request['context']; "
        "print(json.dumps({'parent_hash':request['parent_hash'],"
        "'changed_fields':['prompt_ref'],'config_diff':{'prompt_ref':'p2'},"
        "'required_capabilities':[],'cost_breakdown':" + json.dumps(_cost()) + "}))"
    )


def test_cli_adapter_maps_fake_upstream_proposal(tmp_path) -> None:
    adapter = CliOptimizerAdapter(
        adapter_id="fake-cli",
        command=_command(_proposal_script()),
        workspace_root=tmp_path,
        timeout_seconds=2,
    )
    parent = CandidateVersion(config={"model_ref": "m", "prompt_ref": "p1"})

    proposal = adapter.ask(parent, {})

    assert proposal.optimizer_source == "fake-cli"
    assert proposal.parent_hash == parent.hash
    assert proposal.config_diff == {"prompt_ref": "p2"}
    assert proposal.cost_breakdown is not None
    restored = import_candidate_config(adapter.export_config())
    assert restored.hash == compose_candidate(parent, proposal).hash


def test_cli_adapter_rejects_malformed_upstream_output(tmp_path) -> None:
    adapter = CliOptimizerAdapter(
        adapter_id="broken-cli",
        command=_command("print('not-json')"),
        workspace_root=tmp_path,
        timeout_seconds=2,
    )

    with pytest.raises(CliAdapterError, match="malformed JSON"):
        adapter.ask(CandidateVersion(config={"model_ref": "m"}), {})


def test_cli_adapter_rejects_nonzero_exit_without_trusting_output(tmp_path) -> None:
    adapter = CliOptimizerAdapter(
        adapter_id="failing-cli",
        command=_command("print('not-json'); raise SystemExit(3)"),
        workspace_root=tmp_path,
        timeout_seconds=2,
    )

    with pytest.raises(CliAdapterError, match="exited 3"):
        adapter.ask(CandidateVersion(config={"model_ref": "m"}), {})


def test_cli_adapter_timeout_is_not_retried(tmp_path) -> None:
    adapter = CliOptimizerAdapter(
        adapter_id="slow-cli",
        command=_command("import time; time.sleep(1)"),
        workspace_root=tmp_path,
        timeout_seconds=0.01,
        max_attempts=3,
    )

    with pytest.raises(CliAdapterError) as error:
        adapter.ask(CandidateVersion(config={"model_ref": "m"}), {})

    assert error.value.retryable is False


def test_cli_adapter_rejects_nonzero_exit(tmp_path) -> None:
    adapter = CliOptimizerAdapter(
        adapter_id="failing-cli",
        command=_command("raise SystemExit(3)"),
        workspace_root=tmp_path,
        timeout_seconds=2,
    )
    with pytest.raises(CliAdapterError, match="exited 3"):
        adapter.ask(CandidateVersion(config={"model_ref": "m"}), {})


def test_cli_adapter_export_config_roundtrips_complete_candidate(tmp_path) -> None:
    script = (
        "import json,sys; request=json.load(sys.stdin); "
        "print(json.dumps({'parent_hash':request['parent_hash'],'changed_fields':['prompt_ref'],"
        "'config_diff':{'prompt_ref':'p2'},'required_capabilities':[],'cost_breakdown':"
        + json.dumps(_cost())
        + "}))"
    )
    adapter = CliOptimizerAdapter(
        adapter_id="fake-cli",
        command=_command(script),
        workspace_root=tmp_path,
        timeout_seconds=2,
    )
    parent = CandidateVersion(config={"model_ref": "m", "prompt_ref": "p1"})
    proposal = adapter.ask(parent, {})

    restored = import_candidate_config(adapter.export_config())

    assert restored.hash == compose_candidate(parent, proposal).hash
