from optimizer_platform.bootstrap.fake_experiment import run_fake_experiment
from optimizer_platform.modules.evaluation.domain import GatePolicy, GateStatus
from optimizer_platform.modules.registry.domain import HarnessVersion


# TDD 14: fake end-to-end — promote then roll back
def test_fake_end_to_end():
    baseline = HarnessVersion(model_ref="base", prompt_ref="p1")
    candidate = HarnessVersion(model_ref="cheap", prompt_ref="p2")
    result = run_fake_experiment(
        baseline=baseline,
        candidate=candidate,
        budget_limit=10_000_000,
        policy=GatePolicy(quality_floor=0.8, tolerance=0.0, min_samples=5),
        baseline_quality=0.9,
        candidate_quality=0.92,
    )
    assert result.gate.status is GateStatus.PASS
    assert result.promoted_hash == candidate.content_hash
    assert result.rolled_back_to == baseline.content_hash
    assert result.deployment.generation == 3  # promote + rollback


def test_fake_end_to_end_regression_blocks_promotion():
    baseline = HarnessVersion(model_ref="base", prompt_ref="p1")
    candidate = HarnessVersion(model_ref="cheap", prompt_ref="p2")
    result = run_fake_experiment(
        baseline=baseline,
        candidate=candidate,
        budget_limit=10_000_000,
        policy=GatePolicy(quality_floor=0.8, tolerance=0.0, min_samples=5),
        baseline_quality=0.9,
        candidate_quality=0.5,
    )
    assert result.gate.status is GateStatus.FAIL
    assert result.promoted_hash is None
    assert result.deployment.active_hash == baseline.content_hash  # baseline remains active