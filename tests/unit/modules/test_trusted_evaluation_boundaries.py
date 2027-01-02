from optimizer_platform.contracts.evaluation import (
    EvaluationEvidence,
    PairedTaskOutcome,
    TaskScore,
)
from optimizer_platform.contracts.execution import CostBreakdown, ExecutionResult
from optimizer_platform.modules.evaluation.domain import GatePolicy, PairedEvaluator


def _cost(value=100):
    # A total reported by a fake verifier is an explicit target-agent total;
    # all other categories are explicitly not applicable in this fixture.
    from optimizer_platform.contracts.execution import NOT_APPLICABLE

    return CostBreakdown(
        target_agent=value,
        candidate_generation=NOT_APPLICABLE,
        reflection=NOT_APPLICABLE,
        judge=NOT_APPLICABLE,
        retries=NOT_APPLICABLE,
        local_compute=NOT_APPLICABLE,
    )


def _pair(task_id="task-1", revision="r1", baseline=1, candidate=1, **kwargs):
    return PairedTaskOutcome(
        task_id=task_id,
        baseline=baseline,
        candidate=candidate,
        task_revision=revision,
        baseline_verifier_success=bool(baseline),
        candidate_verifier_success=bool(candidate),
        **kwargs,
    )


def _result(config_hash="candidate", **kwargs):
    values = {
        "config_hash": config_hash,
        "task_revision": "r1",
        "environment_revision": "env-1",
        "terminal_status": "SUCCEEDED",
        "cost_breakdown": _cost(),
        "idempotency_key": "evidence-1",
    }
    values.update(kwargs)
    return ExecutionResult(**values)


def _baseline_output():
    return [
        TaskScore(
            task_id="task-1",
            score=1,
            task_revision="r1",
            success=True,
        )
    ]


def test_evaluator_requires_baseline_and_candidate_successful_execution():
    baseline = _result(config_hash="baseline", terminal_status="FAILED")
    candidate = _result(output=EvaluationEvidence((_pair(),)))
    report = PairedEvaluator().evaluate(
        baseline,
        candidate,
        GatePolicy(quality_floor=0.0, min_samples=2, min_cost_reduction=0.0),
    )
    assert report.gate_status == "INCONCLUSIVE"
    assert "baseline_execution_not_successful" in report.reasons


def test_evaluator_rejects_mismatched_task_and_environment_revisions():
    baseline = _result(config_hash="baseline", output=_baseline_output())
    candidate = _result(
        task_revision="r2",
        output=EvaluationEvidence(
            (_pair(revision="r2"),),
            task_revision="r2",
            environment_revision="env-1",
            baseline_hash="baseline",
            candidate_hash="candidate",
            evidence_id="evidence-1",
        ),
    )
    report = PairedEvaluator().evaluate(
        baseline,
        candidate,
        GatePolicy(quality_floor=0.0, min_samples=2, min_cost_reduction=0.0),
    )
    assert report.gate_status == "INCONCLUSIVE"
    assert "task_revision_mismatch" in report.reasons


def test_candidate_cannot_replace_trusted_baseline_outcomes():
    baseline = _result(config_hash="baseline", output=_baseline_output())
    forged = _pair(baseline=0, candidate=1)
    candidate = _result(
        output=EvaluationEvidence(
            (forged,),
            task_revision="r1",
            environment_revision="env-1",
            baseline_hash="baseline",
            candidate_hash="candidate",
            evidence_id="evidence-1",
        )
    )
    report = PairedEvaluator().evaluate(
        baseline,
        candidate,
        GatePolicy(quality_floor=0.0, min_samples=2, min_cost_reduction=0.0),
   )
    assert report.gate_status == "INCONCLUSIVE"
    assert "baseline_evidence_mismatch" in report.reasons


def test_evaluator_requires_explicit_task_identity_revision_and_verifier_success():
    baseline = _result(config_hash="baseline", output=_baseline_output())
    candidate = _result(
        output=EvaluationEvidence(
            (
                PairedTaskOutcome("task-1", 1, 1),
                _pair(task_id="task-2"),
            ),
            task_revision="r1",
            environment_revision="env-1",
            baseline_hash="baseline",
            candidate_hash="candidate",
            evidence_id="evidence-1",
        )
    )
    report = PairedEvaluator().evaluate(
        baseline,
        candidate,
        GatePolicy(quality_floor=0.0, min_samples=2, min_cost_reduction=0.0),
    )
    assert report.gate_status == "INCONCLUSIVE"
    assert "invalid_quality_evidence" in report.reasons


def test_evaluator_validates_baseline_evidence_envelope_identity():
    baseline_pairs = (
        _pair(task_id="task-1", baseline=0.5, candidate=1),
        _pair(task_id="task-2", baseline=0.6, candidate=1),
    )
    baseline = _result(
        config_hash="baseline",
        idempotency_key="baseline-evidence",
        output=EvaluationEvidence(
            baseline_pairs,
            task_revision="r1",
            environment_revision="env-1",
            baseline_hash="forged-baseline",
            candidate_hash="baseline",
            evidence_id="baseline-evidence",
        ),
    )
    candidate = _result(
        cost_breakdown=_cost(50),
        output=EvaluationEvidence(
            baseline_pairs,
            task_revision="r1",
            environment_revision="env-1",
            baseline_hash="baseline",
            candidate_hash="candidate",
            evidence_id="evidence-1",
        )
    )
    report = PairedEvaluator().evaluate(
        baseline,
        candidate,
        GatePolicy(quality_floor=0.0, min_samples=2, min_cost_reduction=0.0),
    )
    assert report.gate_status == "INCONCLUSIVE"
    assert "evidence_identity_mismatch" in report.reasons


def test_evaluator_checks_evidence_identity_and_candidate_hash():
    baseline = _result(config_hash="baseline", output=_baseline_output())
    candidate = _result(
        output=EvaluationEvidence(
            (_pair(), _pair(task_id="task-2")),
            task_revision="r1",
            environment_revision="env-1",
            baseline_hash="baseline",
            candidate_hash="forged-candidate",
            evidence_id="evidence-1",
        )
    )
    report = PairedEvaluator().evaluate(
        baseline,
        candidate,
        GatePolicy(quality_floor=0.0, min_samples=2, min_cost_reduction=0.0),
        )
    assert report.gate_status == "INCONCLUSIVE"
    assert "evidence_identity_mismatch" in report.reasons
