from __future__ import annotations

import sys
from dataclasses import replace

from test_local_harness import _execution

from optimizer_platform.integrations.evaluators.independent import IndependentVerifier
from optimizer_platform.modules.evaluation.domain import GatePolicy


def test_verifier_cannot_omit_mandatory_check_via_candidate_config(tmp_path) -> None:
    command = (
        sys.executable,
        "-c",
        "import json; from pathlib import Path; score=float(Path('score.txt').read_text()); print(json.dumps({'score': score, 'success': True}))",
    )
    registry = {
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
    baseline = _execution(
        "b" * 64, "baseline-key", [tmp_path / "b1", tmp_path / "b2"], [0.1, 0.2]
    )
    candidate = _execution(
        "c" * 64, "candidate-key", [tmp_path / "c1", tmp_path / "c2"], [0.9, 0.8]
    )
    baseline = replace(baseline, config={"verification_order": ["score"]})
    candidate = replace(candidate, config={"verification_order": ["lint"]})
    verifier = IndependentVerifier(
        verifiers={"score": command, "lint": command},
        task_registry=registry,
        workspace_root=tmp_path,
        timeout_seconds=2,
    )

    report = verifier.evaluate(
        baseline,
        candidate,
        GatePolicy(quality_floor=0.5, min_samples=2, min_cost_reduction=0.1),
    )

    assert report.gate_status == "INCONCLUSIVE"
    assert "mandatory_verification_omitted" in report.reasons


def test_verifier_applies_requested_order_to_both_sides(tmp_path) -> None:
    def command(name: str) -> tuple[str, ...]:
        return (
            sys.executable,
            "-c",
            f"import json; from pathlib import Path; Path('verification.log').open('a').write('{name}\\n'); score=float(Path('score.txt').read_text()); print(json.dumps({{'score': score, 'success': True}}))",
        )

    registry = {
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
    baseline = _execution(
        "b" * 64, "baseline-key", [tmp_path / "b1", tmp_path / "b2"], [0.1, 0.2]
    )
    candidate = _execution(
        "c" * 64, "candidate-key", [tmp_path / "c1", tmp_path / "c2"], [0.9, 0.8]
    )
    baseline = replace(baseline, config={"verification_order": ["lint", "score"]})
    candidate = replace(candidate, config={"verification_order": ["lint", "score"]})
    verifier = IndependentVerifier(
        verifiers={"score": command("score"), "lint": command("lint")},
        task_registry=registry,
        workspace_root=tmp_path,
        timeout_seconds=2,
    )

    report = verifier.evaluate(
        baseline,
        candidate,
        GatePolicy(quality_floor=0.5, min_samples=2, min_cost_reduction=0.1),
    )

    assert report.gate_status == "PASS"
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
