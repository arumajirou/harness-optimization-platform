from __future__ import annotations

import sys
from pathlib import Path

from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.execution import (
    NOT_APPLICABLE,
    CostBreakdown,
    ExecutionResult,
)
from optimizer_platform.integrations.evaluators.independent import IndependentVerifier
from optimizer_platform.modules.evaluation.domain import GatePolicy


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
    config_hash: str,
    key: str,
    workspaces: list[Path],
    scores: list[float],
    config: dict | None = None,
) -> ExecutionResult:
    outputs = []
    for index, (workspace, score) in enumerate(zip(workspaces, scores), 1):
        workspace.mkdir(parents=True, exist_ok=True)
        (workspace / "score.txt").write_text(str(score))
        outputs.append(
            {
                "task": {
                    "task_id": f"t{index}",
                    "revision": "r1",
                    "split": "validation",
                    "verifier_ref": "score",
                    "environment_digest": "env-1",
                },
                "workspace": str(workspace),
            }
        )
    return ExecutionResult(
        config_hash=config_hash,
        task_revision="r1",
        environment_revision="env-1",
        terminal_status="SUCCEEDED",
        cost_breakdown=_cost(100 if config_hash.startswith("b") else 50),
        output=outputs,
        idempotency_key=key,
        verifier_revision="verifier-1",
        config=config or {},
    )


def _registry() -> dict[tuple[str, str], dict]:
    return {
        (f"t{index}", "r1"): {
            "verifier_ref": "score",
            "mandatory_verifiers": ["score"],
            "allowed_verifiers": ["score", "lint"],
            "split": "validation",
            "environment_digest": "env-1",
            "verifier_revision": "verifier-1",
        }
        for index in (1, 2)
    }


def _command(name: str) -> tuple[str, ...]:
    return (
        sys.executable,
        "-c",
        f"import json; from pathlib import Path; Path('verification.log').open('a').write('{name}\\n'); score=float(Path('score.txt').read_text()); print(json.dumps({{'score': score, 'success': True}}))",
    )


def _verifier(tmp_path: Path) -> IndependentVerifier:
    return IndependentVerifier(
        verifiers={"score": _command("score"), "lint": _command("lint")},
        task_registry=_registry(),
        workspace_root=tmp_path,
        timeout_seconds=2,
    )


def _pair(
    tmp_path: Path, candidate_config: dict
) -> tuple[ExecutionResult, ExecutionResult]:
    baseline = _execution(
        "b" * 64,
        "baseline-key",
        [tmp_path / "b1", tmp_path / "b2"],
        [0.1, 0.2],
        {"verification_order": ["lint", "score"]},
    )
    candidate = _execution(
        "c" * 64,
        "candidate-key",
        [tmp_path / "c1", tmp_path / "c2"],
        [0.9, 0.8],
        candidate_config,
    )
    return baseline, candidate


def test_verifier_cannot_omit_mandatory_check_via_candidate_config(tmp_path) -> None:
    baseline, candidate = _pair(tmp_path, {"verification_order": ["lint"]})

    report = _verifier(tmp_path).evaluate(
        baseline,
        candidate,
        GatePolicy(quality_floor=0.5, min_samples=2, min_cost_reduction=0.1),
    )

    assert isinstance(report, EvaluationReport)
    assert report.gate_status == "INCONCLUSIVE"
    assert "mandatory_verification_omitted" in report.reasons


def test_verifier_applies_requested_order_to_both_sides(tmp_path) -> None:
    baseline, candidate = _pair(tmp_path, {"verification_order": ["lint", "score"]})

    report = _verifier(tmp_path).evaluate(
        baseline,
        candidate,
        GatePolicy(quality_floor=0.5, min_samples=2, min_cost_reduction=0.1),
    )

    assert report.gate_status == "PASS", report.reasons
    for workspace in (
        tmp_path / "b1",
        tmp_path / "b2",
        tmp_path / "c1",
        tmp_path / "c2",
    ):
        assert (workspace / "verification.log").read_text().splitlines() == [
            "lint",
            "score",
        ]
