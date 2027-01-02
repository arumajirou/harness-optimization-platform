from __future__ import annotations

import sys
from pathlib import Path

import pytest

from optimizer_platform.contracts.capabilities import UnsupportedCapability
from optimizer_platform.contracts.execution import (
    NOT_APPLICABLE,
    CostBreakdown,
    ExecutionRequest,
    ExecutionResult,
)
from optimizer_platform.integrations.evaluators.independent import IndependentVerifier
from optimizer_platform.integrations.sandboxes.local import LocalSandboxRunner


def _task(task_id: str = "t1", command: tuple[str, ...] | None = None) -> dict:
    return {
        "task_id": task_id,
        "revision": "r1",
        "split": "validation",
        "input": "hello",
        "command": command
        or (
            sys.executable,
            "-c",
            "from pathlib import Path; Path('output.txt').write_text(Path('input.txt').read_text().upper())",
        ),
        "verifier_ref": "score",
        "environment_digest": "env-1",
    }


def _request(task: dict) -> ExecutionRequest:
    return ExecutionRequest(
        config_hash="c" * 64,
        task_revision="r1",
        environment_revision="env-1",
        idempotency_key="key-1",
        reservation_id="reservation-1",
        config={"workspace_profile": "local"},
        task=task,
        verifier_revision="verifier-1",
    )


def test_local_sandbox_executes_allowed_command_and_records_cost(tmp_path) -> None:
    task = _task()
    runner = LocalSandboxRunner(
        tmp_path,
        allowed_commands={task["command"]},
        local_compute_rate_micro_usd_per_second=1000,
    )

    result = runner.run(_request(task))

    assert result.terminal_status == "SUCCEEDED"
    assert Path(result.output["workspace"], "output.txt").read_text() == "HELLO"
    assert result.output["task"]["task_id"] == "t1"
    assert result.cost_breakdown.local_compute is not None
    assert result.verifier_revision == "verifier-1"


def test_local_sandbox_rejects_unapproved_command_before_execution(tmp_path) -> None:
    task = _task(command=("echo", "not-allowed"))
    runner = LocalSandboxRunner(tmp_path, allowed_commands=set())

    with pytest.raises(UnsupportedCapability):
        runner.run(_request(task))
    assert list(tmp_path.iterdir()) == []


def _cost(target: int) -> CostBreakdown:
    return CostBreakdown(
        target_agent=target,
        candidate_generation=NOT_APPLICABLE,
        reflection=NOT_APPLICABLE,
        judge=NOT_APPLICABLE,
        retries=NOT_APPLICABLE,
        local_compute=NOT_APPLICABLE,
    )


def _execution(
    config_hash: str, key: str, workspaces: list[Path], scores: list[float]
) -> ExecutionResult:
    outputs = []
    for index, (workspace, score) in enumerate(zip(workspaces, scores), 1):
        workspace.mkdir()
        (workspace / "score.txt").write_text(str(score))
        outputs.append({"task": _task(f"t{index}"), "workspace": str(workspace)})
    return ExecutionResult(
        config_hash=config_hash,
        task_revision="r1",
        environment_revision="env-1",
        terminal_status="SUCCEEDED",
        output=outputs,
        cost_breakdown=_cost(600_000 if config_hash == "b" * 64 else 500_000),
        idempotency_key=key,
        verifier_revision="verifier-1",
    )


def test_independent_verifier_runs_trusted_commands_and_builds_gate(tmp_path) -> None:
    command = (
        sys.executable,
        "-c",
        "import json; from pathlib import Path; score=float(Path('score.txt').read_text()); print(json.dumps({'score': score, 'success': True}))",
    )
    registry = {
        (f"t{index}", "r1"): {
            "verifier_ref": "score",
            "split": "validation",
            "environment_digest": "env-1",
        }
        for index in (1, 2)
    }
    baseline = _execution(
        "b" * 64, "baseline-key", [tmp_path / "b1", tmp_path / "b2"], [0.1, 0.2]
    )
    candidate = _execution(
        "c" * 64, "candidate-key", [tmp_path / "c1", tmp_path / "c2"], [0.9, 0.8]
    )
    verifier = IndependentVerifier(
        verifiers={"score": command},
        task_registry=registry,
        workspace_root=tmp_path,
        timeout_seconds=2,
    )

    from optimizer_platform.modules.evaluation.domain import GatePolicy

    report = verifier.evaluate(
        baseline,
        candidate,
        GatePolicy(quality_floor=0.5, min_samples=2, min_cost_reduction=0.1),
    )

    assert report.gate_status == "PASS"
    assert report.baseline_hash == "b" * 64
    assert report.candidate_hash == "c" * 64
    assert report.evidence_id == "candidate-key"
    assert report.evaluation_split == "validation"
