#!/usr/bin/env python3
"""F06 (Issue #24): independent reference comparison for the holdout gate.

Compares the platform's GatePolicy decision with an independent statsmodels
computation (pinned 0.15.0) on the same synthetic paired outcomes.  This is a
verification script only: statsmodels is never imported by business code and
uv.lock stays unchanged (Ruling B: a pinned PyPI install is not a gate).

Run with the system interpreter after installing the pinned version::

    python3 -m pip install --user --break-system-packages statsmodels==0.15.0
    PYTHONPATH=src python3 scripts/verify_holdout_reference.py \
        --evidence var/runs/<run>/holdout-reference.json

Exits 0 only when the regression scenario agrees with statsmodels within
1e-9 and the zero-variance scenario demonstrates the gate's hold (never an
automatic PASS on identical scores).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import statsmodels
import statsmodels.api as sm

from optimizer_platform.contracts.evaluation import PairedTaskOutcome
from optimizer_platform.contracts.execution import NOT_APPLICABLE, CostBreakdown
from optimizer_platform.modules.evaluation.domain import GatePolicy, GateStatus, evaluate_gate

STATSMODELS_PIN = "statsmodels==0.15.0"


def _cost(target: int) -> CostBreakdown:
    return CostBreakdown(
        target_agent=target,
        candidate_generation=NOT_APPLICABLE,
        reflection=NOT_APPLICABLE,
        judge=NOT_APPLICABLE,
        retries=NOT_APPLICABLE,
        local_compute=NOT_APPLICABLE,
    )


def _pairs(baseline: list[float], candidate: list[float]) -> list[PairedTaskOutcome]:
    return [
        PairedTaskOutcome(
            str(index),
            b,
            c,
            task_revision="r1",
            baseline_verifier_success=True,
            candidate_verifier_success=True,
        )
        for index, (b, c) in enumerate(zip(baseline, candidate))
    ]


def _statsmodels_bound(differences: list[float], confidence: float) -> tuple[float, float]:
    """Independent one-sided non-inferiority bound via statsmodels OLS.

    The OLS intercept on the paired differences is the mean difference; a
    two-sided confidence interval at level ``1 - 2 * (1 - confidence)`` has
    its lower edge at ``mean - t(confidence) * SE``, the same one-sided
    Student-t bound the gate uses.
    """

    values = np.asarray(differences, dtype=float)
    model = sm.OLS(values, sm.add_constant(np.zeros(len(values)))).fit()
    alpha = 2.0 * (1.0 - confidence)
    lower = float(model.conf_int(alpha=alpha)[0][0])
    return float(model.params[0]), lower


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()

    policy = GatePolicy(
        quality_floor=0.5, tolerance=0.0, min_samples=2, confidence_level=0.95
    )
    baseline_scores = [0.9, 0.8]
    candidate_scores = [0.4, 0.45]
    differences = [c - b for b, c in zip(baseline_scores, candidate_scores)]

    gate = evaluate_gate(
        policy,
        paired_outcomes=_pairs(baseline_scores, candidate_scores),
        baseline_cost=_cost(600_000),
        candidate_cost=_cost(500_000),
    )
    mean_difference, reference_bound = _statsmodels_bound(differences, policy.confidence_level)
    bound_error = abs((gate.confidence_bound or 0.0) - reference_bound)
    reference_verdict = "regression" if reference_bound < -policy.tolerance else "non_inferior"
    gate_verdict = "regression" if "quality_regression" in gate.reasons else "non_inferior"

    # Zero-variance applicability limit: identical scores must never auto-PASS.
    zero_gate = evaluate_gate(
        policy,
        paired_outcomes=_pairs([0.7, 0.7], [0.7, 0.7]),
        baseline_cost=_cost(600_000),
        candidate_cost=_cost(500_000),
    )
    zero_mean, zero_bound = _statsmodels_bound([0.0, 0.0], policy.confidence_level)

    evidence = {
        "statsmodels_pin": STATSMODELS_PIN,
        "statsmodels_version": statsmodels.__version__,
        "python": sys.version.split()[0],
        "scenario_regression": {
            "baseline_scores": baseline_scores,
            "candidate_scores": candidate_scores,
            "differences": differences,
            "gate_status": gate.status.value,
            "gate_reasons": list(gate.reasons),
            "gate_confidence_bound": gate.confidence_bound,
            "statsmodels_mean_difference": mean_difference,
            "statsmodels_confidence_bound": reference_bound,
            "bound_abs_error": bound_error,
            "gate_verdict": gate_verdict,
            "statsmodels_verdict": reference_verdict,
            "verdict_agrees": gate_verdict == reference_verdict,
        },
        "scenario_zero_variance": {
            "gate_status": zero_gate.status.value,
            "gate_reasons": list(zero_gate.reasons),
            "gate_confidence_bound": zero_gate.confidence_bound,
            "statsmodels_mean_difference": zero_mean,
            "statsmodels_confidence_bound": zero_bound,
            "note": (
                "statsmodels returns a degenerate bound at zero variance; the "
                "gate holds with zero_variance instead of manufacturing a PASS"
            ),
        },
    }

    ok = (
        gate.status is GateStatus.FAIL
        and gate_verdict == reference_verdict
        and bound_error <= 1e-9
        and zero_gate.status is GateStatus.INCONCLUSIVE
        and "zero_variance" in zero_gate.reasons
    )
    evidence["pass"] = ok
    args.evidence.parent.mkdir(parents=True, exist_ok=True)
    args.evidence.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(evidence, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())