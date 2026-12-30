import pytest

from optimizer_platform.bootstrap.experiment_runner import ExperimentRunner
from optimizer_platform.bootstrap.fake_experiment import build_experiment_runner
from optimizer_platform.contracts.candidate import CandidateProposal
from optimizer_platform.contracts.capabilities import (
    CAP_CANCEL,
    AdapterCapabilities,
    UnsupportedCapability,
)
from optimizer_platform.contracts.evaluation import (
    EvaluationEvidence,
    EvaluationReport,
    PairedTaskOutcome,
)
from optimizer_platform.contracts.execution import (
    NOT_APPLICABLE,
    CostBreakdown,
    ExecutionResult,
)
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore
from optimizer_platform.integrations.fakes import (
    FakeOptimizerA,
    FakeOptimizerB,
    FakeRunner,
)
from optimizer_platform.modules.evaluation.domain import PairedEvaluator
from optimizer_platform.modules.experiments.domain import BudgetError


def _cost(target):
    return CostBreakdown(
        target_agent=target,
        candidate_generation=NOT_APPLICABLE,
        reflection=NOT_APPLICABLE,
        judge=NOT_APPLICABLE,
        retries=NOT_APPLICABLE,
        local_compute=NOT_APPLICABLE,
    )


def _create(
    store, experiment_id, *, optimizer_enabled=False, candidate_score=1, min_samples=2
):
    pairs = [
        {
            "task_id": str(i),
            "baseline": 0.99 if candidate_score in (0, 1) and i % 2 == 0 else 1,
            "candidate": candidate_score,
            "task_revision": "r1",
            "baseline_verifier_success": True,
            "candidate_verifier_success": bool(candidate_score),
        }
        for i in range(10)
    ]
    store.create_experiment(
        experiment_id=experiment_id,
        baseline={"model_ref": "base", "prompt_ref": "p"},
        candidate={"model_ref": "candidate", "prompt_ref": "p"},
        budget_limit=10_000_000,
        quality_floor=0.5,
        tolerance=0.0,
        min_samples=min_samples,
        baseline_quality=1.0,
        candidate_quality=float(candidate_score),
        details={
            "paired_outcomes": pairs,
            "baseline_outcomes": [
                {
                    "task_id": str(i),
                    "score": 0.99 if candidate_score in (0, 1) and i % 2 == 0 else 1,
                    "task_revision": "r1",
                    "success": True,
                }
                for i in range(10)
            ],
            "baseline_cost": _cost(600_000),
            "candidate_cost": _cost(500_000),
            "optimizer_enabled": optimizer_enabled,
        },
    )


def _pair(index, baseline=1, candidate=1):
    if baseline == 1 and candidate in (0, 1):
        baseline = 0.99 if index % 2 == 0 else 1
    return PairedTaskOutcome(
        str(index),
        baseline,
        candidate,
        task_revision="r1",
        baseline_verifier_success=bool(baseline),
        candidate_verifier_success=bool(candidate),
    )


def _runner(output_pairs=None, **kwargs):
    pairs = output_pairs or [_pair(i) for i in range(10)]
    return FakeRunner(
        default_result=ExecutionResult(
            output=EvaluationEvidence(tuple(pairs)),
            cost_breakdown=_cost(500_000),
            **kwargs,
        )
    )


def test_two_fake_optimizers_run_through_same_application_flow(tmp_path):
    for experiment_id, optimizer in (
        ("a", FakeOptimizerA(options=[{"prompt_ref": "p-new"}], feedback=[1])),
        (
            "b",
            FakeOptimizerB(options=[{"reasoning_policy": {"budget": 2}}], feedback=[1]),
        ),
    ):
        store = SqliteStore(tmp_path / f"{experiment_id}.sqlite")
        _create(store, experiment_id, optimizer_enabled=True)
        result = build_experiment_runner(
            store, experiment_id, runner=_runner(), optimizer=optimizer
        ).run(experiment_id)
        assert result.gate_status == "PASS"
        assert result.promoted
        assert store.active() == result.candidate_hash
        store.close()


def test_optimizer_with_unknown_cost_coverage_cannot_promote(tmp_path):
    store = SqliteStore(tmp_path / "unknown-optimizer-cost.sqlite")
    _create(store, "e", optimizer_enabled=True)
    optimizer = FakeOptimizerA(
        options=[{"prompt_ref": "p-new"}],
        feedback=[1],
        cost_breakdown=CostBreakdown(target_agent=0),
    )
    runner = _runner()
    result = build_experiment_runner(
        store, "e", runner=runner, optimizer=optimizer
    ).run("e")
    assert result.gate_status == "INCONCLUSIVE"
    assert "unknown_cost" in result.reasons
    assert not result.promoted
    assert store.active() is None
    store.close()


def test_capability_rejection_happens_before_execution(tmp_path):
    class RequiringOptimizer(FakeOptimizerA):
        def ask(self, parent, context):
            proposal = super().ask(parent, context)
            return CandidateProposal(
                optimizer_source=proposal.optimizer_source,
                parent_hash=proposal.parent_hash,
                changed_fields=proposal.changed_fields,
                config_diff=proposal.config_diff,
                required_capabilities=frozenset({CAP_CANCEL}),
            )

    class LimitedRunner(FakeRunner):
        def capabilities(self):
            return AdapterCapabilities()

    store = SqliteStore(tmp_path / "cap.sqlite")
    _create(store, "e", optimizer_enabled=True)
    optimizer = RequiringOptimizer(options=[{"prompt_ref": "p-new"}], feedback=[1])
    with pytest.raises(UnsupportedCapability):
        build_experiment_runner(
            store, "e", runner=LimitedRunner(), optimizer=optimizer
        ).run("e")
    assert store.list_trials("e") == []
    store.close()


def test_uncertain_external_outcome_is_persistent_and_not_repeated(tmp_path):
    db = tmp_path / "uncertain.sqlite"
    store = SqliteStore(db)
    _create(store, "e")
    uncertain = FakeRunner(
        default_result=ExecutionResult(
            output=EvaluationEvidence(tuple(_pair(i) for i in range(10))),
            terminal_status="FAILED",
            execution_state="UNCERTAIN",
            billing_state="UNKNOWN",
            cost_breakdown=CostBreakdown(target_agent=None),
        )
    )
    first = build_experiment_runner(store, "e", runner=uncertain).run("e")
    assert first.gate_status == "INCONCLUSIVE"
    assert uncertain.call_count == 1
    assert store.list_trials("e")[0]["status"] == "EXECUTION_UNCERTAIN"
    store.close()

    reopened = SqliteStore(db)
    second_runner = _runner()
    second = build_experiment_runner(reopened, "e", runner=second_runner).run("e")
    assert second.resumed
    assert second.gate_status == "INCONCLUSIVE"
    assert second_runner.call_count == 0
    reopened.close()


def test_failed_recovery_settlement_cannot_return_stale_pass(tmp_path):
    class FailingSettlementStore(SqliteStore):
        def settle(self, *args, **kwargs):
            raise BudgetError("injected settlement failure")

    store = FailingSettlementStore(tmp_path / "failed-recovery.sqlite")
    _create(store, "e")
    spec = store.get_experiment("e")
    candidate_hash = spec["candidate_hash"]
    key = f"e:{candidate_hash}:r1:1"
    reservation = store.reserve("e", 1_000_000)
    store.insert_trial(
        "running-trial", "e", candidate_hash, "r1", 1, key, "RUNNING", 1_000_000
    )
    store.save_execution(
        "e",
        ExecutionResult(
            config_hash=candidate_hash,
            output=EvaluationEvidence(tuple(_pair(i) for i in range(10))),
            cost_breakdown=_cost(500_000),
            idempotency_key=key,
            reservation_id=reservation,
        ),
    )
    store.save_evaluation(
        "e",
        candidate_hash,
        EvaluationReport(
            gate_status="PASS",
            candidate_hash=candidate_hash,
            evidence_id=key,
            task_revision="r1",
            environment_revision="fake-env",
        ),
    )

    result = build_experiment_runner(store, "e", runner=_runner()).run("e")

    assert result.gate_status == "INCONCLUSIVE"
    assert "budget_reconciliation_required" in result.reasons
    assert store.list_trials("e")[0]["status"] == "RUNNING"
    store.close()


def test_stale_pass_report_revision_cannot_promote_on_restart(tmp_path):
    store = SqliteStore(tmp_path / "stale-report.sqlite")
    _create(store, "e")
    spec = store.get_experiment("e")
    candidate_hash = spec["candidate_hash"]
    key = f"e:{candidate_hash}:r1:1"
    store.insert_trial(
        "terminal-stale-report",
        "e",
        candidate_hash,
        "r1",
        1,
        key,
        "SUCCEEDED",
        1_000_000,
    )
    store.save_evaluation(
        "e",
        candidate_hash,
        EvaluationReport(
            gate_status="PASS",
            candidate_hash=candidate_hash,
            baseline_hash=spec["baseline_hash"],
            evidence_id=key,
            task_revision="r0",
            environment_revision="fake-env",
        ),
    )
    runner = _runner()
    result = build_experiment_runner(store, "e", runner=runner).run("e")
    assert result.gate_status == "INCONCLUSIVE"
    assert not result.promoted
    assert store.active() is None
    assert runner.call_count == 0
    store.close()


def test_crash_after_evaluation_recovers_pending_promotion(tmp_path):
    class SimulatedCrash(BaseException):
        pass

    class CrashStore(SqliteStore):
        def save_evaluation(self, experiment_id, candidate_hash, report):
            super().save_evaluation(experiment_id, candidate_hash, report)
            raise SimulatedCrash()

    db = tmp_path / "crash-after-evaluation.sqlite"
    store = CrashStore(db)
    _create(store, "e")
    spec = store.get_experiment("e")
    store.promote(spec["baseline_hash"], spec["baseline_hash"], 0)
    runner = _runner()
    with pytest.raises(SimulatedCrash):
        build_experiment_runner(store, "e", runner=runner).run("e")
    assert store.get_evaluation("e", spec["candidate_hash"]).gate_status == "PASS"
    assert store.active() == spec["baseline_hash"]
    store.close()

    reopened = SqliteStore(db)
    restart_runner = _runner()
    result = build_experiment_runner(reopened, "e", runner=restart_runner).run("e")

    assert restart_runner.call_count == 0
    assert result.resumed
    assert result.gate_status == "PASS"
    assert result.promoted
    assert reopened.active() == spec["candidate_hash"]
    reopened.close()


def test_restart_does_not_undo_rollback_for_evaluated_candidate(tmp_path):
    store = SqliteStore(tmp_path / "rollback-restart.sqlite")
    _create(store, "e")
    spec = store.get_experiment("e")
    store.promote(spec["baseline_hash"], spec["baseline_hash"], 0)
    application = build_experiment_runner(store, "e", runner=_runner())
    assert application.run("e").promoted
    rolled_back = store.rollback()
    generation = rolled_back.generation

    result = application.run("e")

    assert result.gate_status == "PASS"
    assert not result.promoted
    assert store.active() == spec["baseline_hash"]
    assert store.load_deployment().generation == generation
    store.close()


def test_crash_after_settlement_recovers_without_duplicate_execution(tmp_path):
    class SimulatedCrash(BaseException):
        pass

    class CrashStore(SqliteStore):
        def finalize_trial(self, trial_id, status, actual_cost):
            raise SimulatedCrash()

    db = tmp_path / "crash-after-settlement.sqlite"
    store = CrashStore(db)
    _create(store, "e")
    runner = _runner()
    with pytest.raises(SimulatedCrash):
        build_experiment_runner(store, "e", runner=runner).run("e")
    key = runner.calls[0].idempotency_key
    assert store.get_execution(key) is not None
    store.close()

    reopened = SqliteStore(db)
    restart_runner = _runner()
    result = build_experiment_runner(reopened, "e", runner=restart_runner).run("e")
    assert restart_runner.call_count == 0
    assert result.resumed
    assert result.gate_status == "PASS"
    assert result.promoted
    assert reopened.active() == result.candidate_hash
    assert reopened.list_trials("e")[0]["status"] == "SUCCEEDED"
    assert reopened.budget_snapshot("e")["settled_total"] == 500_000
    reopened.close()


def test_application_persists_request_reservation_on_custom_runner_result(tmp_path):
    class CustomRunner(FakeRunner):
        def run(self, request):
            self.call_count += 1
            self.calls.append(request)
            return ExecutionResult(
                output=EvaluationEvidence(tuple(_pair(i) for i in range(10))),
                cost_breakdown=_cost(500_000),
                idempotency_key=request.idempotency_key,
            )

    store = SqliteStore(tmp_path / "reservation-reference.sqlite")
    _create(store, "e")
    runner = CustomRunner()
    result = build_experiment_runner(store, "e", runner=runner).run("e")
    assert result.gate_status == "PASS"
    saved = store.get_execution(runner.calls[0].idempotency_key)
    assert saved is not None
    assert saved.reservation_id == runner.calls[0].reservation_id
    store.close()


def test_failed_execution_cannot_pass_or_promote(tmp_path):
    store = SqliteStore(tmp_path / "failed-execution.sqlite")
    _create(store, "e")

    result = build_experiment_runner(
        store, "e", runner=_runner(terminal_status="FAILED")
    ).run("e")

    assert result.gate_status == "INCONCLUSIVE"
    assert "execution_not_successful" in result.reasons
    assert not result.promoted
    assert store.active() is None
    store.close()


def test_runner_without_paired_output_cannot_use_fake_spec_as_evidence(tmp_path):
    store = SqliteStore(tmp_path / "no-fabricated-evidence.sqlite")
    _create(store, "e")
    runner = FakeRunner(
        default_result=ExecutionResult(
            output=None,
            cost_breakdown=_cost(500_000),
        )
    )
    result = build_experiment_runner(store, "e", runner=runner).run("e")
    assert result.gate_status == "INCONCLUSIVE"
    assert "paired_evidence_required" in result.reasons
    assert not result.promoted
    store.close()


def test_terminal_trial_without_execution_evidence_cannot_pass_on_restart(tmp_path):
    store = SqliteStore(tmp_path / "missing-evidence.sqlite")
    _create(store, "e")
    spec = store.get_experiment("e")
    candidate_hash = spec["candidate_hash"]
    key = f"e:{candidate_hash}:r1:1"
    store.insert_trial(
        "terminal-without-result",
        "e",
        candidate_hash,
        "r1",
        1,
        key,
        "SUCCEEDED",
        1_000_000,
    )

    runner = _runner()
    result = build_experiment_runner(store, "e", runner=runner).run("e")

    assert runner.call_count == 0
    assert result.resumed
    assert result.gate_status == "INCONCLUSIVE"
    assert "execution_evidence_missing" in result.reasons
    store.close()


def test_terminal_execution_without_reservation_intent_cannot_pass_on_restart(tmp_path):
    store = SqliteStore(tmp_path / "terminal-without-intent.sqlite")
    _create(store, "e")
    spec = store.get_experiment("e")
    candidate_hash = spec["candidate_hash"]
    key = f"e:{candidate_hash}:r1:1"
    store.insert_trial(
        "terminal-without-intent",
        "e",
        candidate_hash,
        "r1",
        1,
        key,
        "SUCCEEDED",
        1_000_000,
    )
    store.save_execution(
        "e",
        ExecutionResult(
            config_hash=candidate_hash,
            task_revision="r1",
            environment_revision="fake-env",
            output=EvaluationEvidence(tuple(_pair(i) for i in range(10))),
            cost_breakdown=_cost(500_000),
            idempotency_key=key,
        ),
    )
    runner = _runner()
    result = build_experiment_runner(store, "e", runner=runner).run("e")
    assert result.gate_status == "INCONCLUSIVE"
    assert "budget_reconciliation_required" in result.reasons
    assert not result.promoted
    assert runner.call_count == 0
    store.close()


def test_resume_reconciles_persisted_terminal_execution(tmp_path):
    store = SqliteStore(tmp_path / "reconcile.sqlite")
    _create(store, "e")
    spec = store.get_experiment("e")
    candidate_hash = spec["candidate_hash"]
    key = f"e:{candidate_hash}:r1:1"
    reservation = store.reserve("e", 1_000_000)
    other_reservation = store.reserve("e", 100_000)
    store.insert_trial(
        "running-trial", "e", candidate_hash, "r1", 1, key, "RUNNING", 1_000_000
    )
    store.save_execution(
        "e",
        ExecutionResult(
            config_hash=candidate_hash,
            task_revision="r1",
            environment_revision="fake-env",
            output=EvaluationEvidence(tuple(_pair(i) for i in range(10))),
            cost_breakdown=_cost(500_000),
            idempotency_key=key,
            reservation_id=reservation,
        ),
    )

    runner = _runner()
    result = build_experiment_runner(store, "e", runner=runner).run("e")

    assert runner.call_count == 0
    assert result.resumed
    assert result.gate_status == "PASS"
    trial = store.list_trials("e")[0]
    assert trial["status"] == "SUCCEEDED"
    assert trial["actual_cost"] == 500_000
    assert store.budget_snapshot("e")["settled_total"] == 500_000
    assert store.budget_snapshot("e")["open_total"] == 100_000
    assert store.budget_snapshot("e")["open_reservations"] == [other_reservation]
    store.close()


def test_recovery_does_not_guess_open_reservation_without_reference(tmp_path):
    store = SqliteStore(tmp_path / "no-reservation-guess.sqlite")
    _create(store, "e")
    spec = store.get_experiment("e")
    candidate_hash = spec["candidate_hash"]
    key = f"e:{candidate_hash}:r1:1"
    reservation = store.reserve("e", 1_000_000)
    store.insert_trial(
        "running-without-reference",
        "e",
        candidate_hash,
        "r1",
        1,
        key,
        "RUNNING",
        1_000_000,
    )
    store.save_execution(
        "e",
        ExecutionResult(
            config_hash=candidate_hash,
            task_revision="r1",
            environment_revision="fake-env",
            output=EvaluationEvidence(tuple(_pair(i) for i in range(10))),
            cost_breakdown=_cost(500_000),
            idempotency_key=key,
        ),
    )
    runner = _runner()
    result = build_experiment_runner(store, "e", runner=runner).run("e")
    assert result.gate_status == "INCONCLUSIVE"
    assert "budget_reconciliation_required" in result.reasons
    assert runner.call_count == 0
    assert reservation in store.budget_snapshot("e")["open_reservations"]
    store.close()


def test_optimizer_resume_reuses_persisted_candidate_without_asking_again(tmp_path):
    store = SqliteStore(tmp_path / "optimizer-resume.sqlite")
    _create(store, "e", optimizer_enabled=True)
    optimizer = FakeOptimizerA(options=[{"prompt_ref": "p-final"}], feedback=[1])
    runner = _runner()
    application = build_experiment_runner(
        store, "e", runner=runner, optimizer=optimizer
    )

    first = application.run("e")
    second = application.run("e")

    assert first.gate_status == "PASS"
    assert second.resumed
    assert second.candidate_hash == first.candidate_hash
    assert runner.call_count == 1
    assert len(store.list_trials("e")) == 1
    store.close()


def test_restart_without_evaluation_uses_persisted_execution(tmp_path):
    store = SqliteStore(tmp_path / "recovery.sqlite")
    _create(store, "e")
    spec = store.get_experiment("e")
    candidate_hash = spec["candidate_hash"]
    key = f"e:{candidate_hash}:r1:1"
    reservation = store.reserve("e", 1_000_000)
    store.insert_trial(
        "persisted-trial",
        "e",
        candidate_hash,
        "r1",
        1,
        key,
        "SUCCEEDED",
        1_000_000,
        reservation_id=reservation,
    )
    persisted = ExecutionResult(
        config_hash=candidate_hash,
        task_revision="r1",
        environment_revision="fake-env",
        output=EvaluationEvidence(tuple(_pair(i, 1, 0) for i in range(10))),
        cost_breakdown=_cost(500_000),
        idempotency_key=key,
        reservation_id=reservation,
    )
    store.save_execution("e", persisted)
    store.settle(reservation, 500_000)

    runner = _runner()
    result = build_experiment_runner(store, "e", runner=runner).run("e")

    assert runner.call_count == 0
    assert result.resumed
    assert result.gate_status == "FAIL"
    assert result.report is not None
    assert result.report.candidate_quality == 0.0
    store.close()


def test_telemetry_failure_does_not_block_promotion(tmp_path):
    class BrokenEvents:
        def append(self, event):
            raise RuntimeError("telemetry unavailable")

    store = SqliteStore(tmp_path / "telemetry.sqlite")
    _create(store, "e")
    runner = ExperimentRunner(
        store=store,
        runner=_runner(),
        evaluator=PairedEvaluator(),
        budget=store,
        registry=store,
        events=BrokenEvents(),
    )
    result = runner.run("e")
    assert result.gate_status == "PASS"
    assert result.promoted
    store.close()
