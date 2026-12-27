from __future__ import annotations

import sys
from dataclasses import replace

import pytest

from optimizer_platform.bootstrap.experiment_runner import ExperimentRunner
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.execution import (
    NOT_APPLICABLE,
    CostBreakdown,
    ExecutionNotStarted,
)
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore
from optimizer_platform.integrations.sandboxes.local import LocalSandboxRunner


class SimulatedCrash(BaseException):
    pass


class CrashStore(SqliteStore):
    def __init__(self, path) -> None:
        super().__init__(path)
        self.crash_once = True

    def finalize_trial(self, trial_id, status, actual_cost):
        if self.crash_once:
            self.crash_once = False
            raise SimulatedCrash()
        return super().finalize_trial(trial_id, status, actual_cost)


class OneTaskRunner(LocalSandboxRunner):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.calls = 0

    def run(self, request):
        self.calls += 1
        result = super().run(request)
        return replace(
            result,
            cost_breakdown=CostBreakdown(
                target_agent=100,
                candidate_generation=NOT_APPLICABLE,
                reflection=NOT_APPLICABLE,
                judge=NOT_APPLICABLE,
                retries=NOT_APPLICABLE,
                local_compute=NOT_APPLICABLE,
            ),
            billing_state="REPORTED",
        )


class PassEvaluator:
    def evaluate(self, baseline, candidate, policy):
        return EvaluationReport(
            quality=1.0,
            gate_status="PASS",
            baseline_hash=baseline.config_hash,
            candidate_hash=candidate.config_hash,
            task_revision=candidate.task_revision,
            environment_revision=candidate.environment_revision,
            evidence_id=candidate.idempotency_key,
        )


def _setup(path, store_type=SqliteStore, task_count=1):
    store = store_type(path)
    command = (sys.executable, "-c", "pass")
    tasks = [
        {
            "task_id": f"t{index}",
            "revision": "r1",
            "split": "validation",
            "input": "hello",
            "command": command,
            "verifier_ref": "score",
            "environment_digest": "env-1",
        }
        for index in range(1, task_count + 1)
    ]
    store.create_experiment(
        experiment_id="e",
        baseline={"model_ref": "base"},
        candidate={"model_ref": "candidate"},
        budget_limit=10_000_000,
        quality_floor=0.5,
        tolerance=0.0,
        min_samples=2,
        baseline_quality=1.0,
        candidate_quality=1.0,
        details={
            "execution_mode": "executable",
            "tasks": tasks,
            "task_revision": "r1",
            "environment_revision": "env-1",
            "verifier_revision": "verifier-1",
            "optimizer_enabled": False,
            "reservation_micro_usd": 1_000,
            "baseline_reservation_micro_usd": 1_000,
        },
    )
    spec = store.get_experiment("e")
    store.promote(spec["baseline_hash"], spec["baseline_hash"], 0)
    return store, spec, command


def _application(store, runner):
    return ExperimentRunner(
        store=store,
        runner=runner,
        evaluator=PassEvaluator(),
        budget=store,
        registry=store,
        events=store,
    )


def test_crash_after_settlement_recovers_without_duplicate_execution(tmp_path) -> None:
    db = tmp_path / "recovery.sqlite"
    store, _, command = _setup(db, CrashStore)
    runner = OneTaskRunner(tmp_path / "workspaces", allowed_commands={command})
    with pytest.raises(SimulatedCrash):
        _application(store, runner).run_executable("e")
    calls_before_restart = runner.calls
    store.close()

    reopened = SqliteStore(db)
    restart_runner = OneTaskRunner(tmp_path / "workspaces", allowed_commands={command})
    result = _application(reopened, restart_runner).run_executable("e")

    assert result.resumed
    assert result.gate_status == "PASS"
    assert result.promoted
    assert restart_runner.calls == 0
    assert calls_before_restart == 2
    assert reopened.list_trials("e")[0]["status"] == "SUCCEEDED"
    assert reopened.active() == result.candidate_hash
    reopened.close()


def test_dispatch_without_result_is_not_retried(tmp_path) -> None:
    class CrashSaveStore(SqliteStore):
        def save_execution(self, experiment_id, result):
            if result.idempotency_key.startswith("baseline:"):
                raise SimulatedCrash()
            return super().save_execution(experiment_id, result)

    db = tmp_path / "dispatch-recovery.sqlite"
    store, _, command = _setup(db, CrashSaveStore)
    runner = OneTaskRunner(tmp_path / "workspaces", allowed_commands={command})
    with pytest.raises(SimulatedCrash):
        _application(store, runner).run_executable("e")
    store.close()

    reopened = SqliteStore(db)
    restart_runner = OneTaskRunner(tmp_path / "workspaces", allowed_commands={command})
    result = _application(reopened, restart_runner).run_executable("e")

    assert result.gate_status == "INCONCLUSIVE"
    assert restart_runner.calls == 0
    reopened.close()


def test_baseline_start_failure_can_restart_with_same_intent(tmp_path) -> None:
    class FlakyBaselineRunner(OneTaskRunner):
        def __init__(self, *args, **kwargs) -> None:
            super().__init__(*args, **kwargs)
            self.failures = 3

        def run(self, request):
            if request.config["model_ref"] == "base" and self.failures:
                self.failures -= 1
                self.calls += 1
                raise ExecutionNotStarted("connection refused")
            return super().run(request)

    store, _, command = _setup(tmp_path / "baseline-restart.sqlite")
    runner = FlakyBaselineRunner(tmp_path / "workspaces", allowed_commands={command})
    application = _application(store, runner)

    first = application.run_executable("e")
    assert first.gate_status == "INCONCLUSIVE"
    second = application.run_executable("e")

    assert second.gate_status == "PASS"
    assert second.promoted
    assert runner.calls == 5
    store.close()


def test_verifier_revision_mismatch_cannot_promote(tmp_path) -> None:
    class WrongVerifierRunner(OneTaskRunner):
        def run(self, request):
            result = super().run(request)
            if request.config["model_ref"] == "candidate":
                return replace(result, verifier_revision="wrong-verifier")
            return result

    store, _, command = _setup(tmp_path / "verifier.sqlite")
    runner = WrongVerifierRunner(tmp_path / "workspaces", allowed_commands={command})

    result = _application(store, runner).run_executable("e")

    assert result.gate_status == "INCONCLUSIVE"
    assert "verifier_revision_mismatch" in result.reasons
    assert not result.promoted
    store.close()


def test_uncertain_candidate_is_held_without_duplicate_execution(tmp_path) -> None:
    class UncertainRunner(OneTaskRunner):
        def run(self, request):
            result = super().run(request)
            if request.config["model_ref"] == "candidate":
                return replace(
                    result,
                    execution_state="UNCERTAIN",
                    billing_state="UNKNOWN",
                    cost_breakdown=CostBreakdown(),
                )
            return result

    db = tmp_path / "uncertain.sqlite"
    store, _, command = _setup(db)
    runner = UncertainRunner(tmp_path / "workspaces", allowed_commands={command})
    first = _application(store, runner).run_executable("e")
    assert first.gate_status == "INCONCLUSIVE"
    assert runner.calls == 2
    store.close()

    reopened = SqliteStore(db)
    restart_runner = UncertainRunner(tmp_path / "workspaces", allowed_commands={command})
    second = _application(reopened, restart_runner).run_executable("e")
    assert second.resumed
    assert second.gate_status == "INCONCLUSIVE"
    assert restart_runner.calls == 0
    reopened.close()


def test_partial_baseline_start_failure_is_not_restartable(tmp_path) -> None:
    class PartialFailureRunner(OneTaskRunner):
        def run(self, request):
            if (
                request.config["model_ref"] == "base"
                and request.task["task_id"] == "t2"
            ):
                raise ExecutionNotStarted("connection refused")
            return super().run(request)

    store, spec, command = _setup(
        tmp_path / "partial-baseline.sqlite", task_count=2
    )
    runner = PartialFailureRunner(tmp_path / "workspaces", allowed_commands={command})

    result = _application(store, runner).run_executable("e")

    assert result.gate_status == "INCONCLUSIVE"
    intent = store.get_execution_intent(
        f"baseline:{spec['baseline_hash']}:r1:env-1"
    )
    assert intent.dispatch_state == "UNCERTAIN"
    assert store.budget_snapshot("e")["open_total"] > 0
    store.close()


def test_partial_candidate_start_failure_is_held_without_duplicate_execution(tmp_path) -> None:
    class PartialCandidateFailureRunner(OneTaskRunner):
        def run(self, request):
            if (
                request.config["model_ref"] == "candidate"
                and request.task["task_id"] == "t2"
            ):
                raise ExecutionNotStarted("connection refused")
            return super().run(request)

    store, spec, command = _setup(
        tmp_path / "partial-candidate.sqlite", task_count=2
    )
    runner = PartialCandidateFailureRunner(
        tmp_path / "workspaces", allowed_commands={command}
    )
    application = _application(store, runner)

    first = application.run_executable("e")

    assert first.gate_status == "INCONCLUSIVE"
    trial = store.list_trials("e")[0]
    assert trial["status"] == "EXECUTION_UNCERTAIN"
    intent = store.get_execution_intent(
        f"e:{spec['candidate_hash']}:r1:1"
    )
    assert intent.dispatch_state == "UNCERTAIN"
    calls_after_failure = runner.calls
    second = application.run_executable("e")
    assert second.resumed
    assert runner.calls == calls_after_failure
    store.close()


def test_crash_before_baseline_settlement_recovers_reservation(tmp_path) -> None:
    class CrashBaselineSettlementStore(SqliteStore):
        def __init__(self, path) -> None:
            super().__init__(path)
            self.crash_once = True

        def settle(self, reservation_id, actual_micro_usd, experiment_id=None):
            if self.crash_once:
                self.crash_once = False
                raise SimulatedCrash()
            return super().settle(reservation_id, actual_micro_usd, experiment_id)

    db = tmp_path / "baseline-settlement.sqlite"
    store, _, command = _setup(db, CrashBaselineSettlementStore)
    runner = OneTaskRunner(tmp_path / "workspaces", allowed_commands={command})
    with pytest.raises(SimulatedCrash):
        _application(store, runner).run_executable("e")
    store.close()

    reopened = SqliteStore(db)
    restart_runner = OneTaskRunner(tmp_path / "workspaces", allowed_commands={command})
    result = _application(reopened, restart_runner).run_executable("e")

    assert result.gate_status == "PASS"
    assert restart_runner.calls == 1
    budget = reopened.budget_snapshot("e")
    assert budget["open_total"] == 0
    assert budget["settled_total"] == 200
    reopened.close()


def test_crash_after_candidate_execution_save_recovers_without_duplicate(tmp_path) -> None:
    class CrashAfterCandidateSaveStore(SqliteStore):
        def save_execution(self, experiment_id, result):
            super().save_execution(experiment_id, result)
            if isinstance(result.output, list) and not result.idempotency_key.startswith(
                "baseline:"
            ):
                raise SimulatedCrash()

    db = tmp_path / "after-candidate-save.sqlite"
    store, _, command = _setup(db, CrashAfterCandidateSaveStore)
    runner = OneTaskRunner(tmp_path / "workspaces", allowed_commands={command})
    with pytest.raises(SimulatedCrash):
        _application(store, runner).run_executable("e")
    store.close()

    reopened = SqliteStore(db)
    restart_runner = OneTaskRunner(tmp_path / "workspaces", allowed_commands={command})
    result = _application(reopened, restart_runner).run_executable("e")

    assert result.gate_status == "PASS"
    assert restart_runner.calls == 0
    assert reopened.list_trials("e")[0]["status"] == "SUCCEEDED"
    reopened.close()


def test_crash_before_candidate_settlement_recovers_without_duplicate(tmp_path) -> None:
    class CrashCandidateSettlementStore(SqliteStore):
        def __init__(self, path) -> None:
            super().__init__(path)
            self.settle_calls = 0

        def settle(self, reservation_id, actual_micro_usd, experiment_id=None):
            self.settle_calls += 1
            if self.settle_calls == 2:
                raise SimulatedCrash()
            return super().settle(reservation_id, actual_micro_usd, experiment_id)

    db = tmp_path / "before-candidate-settlement.sqlite"
    store, _, command = _setup(db, CrashCandidateSettlementStore)
    runner = OneTaskRunner(tmp_path / "workspaces", allowed_commands={command})
    with pytest.raises(SimulatedCrash):
        _application(store, runner).run_executable("e")
    store.close()

    reopened = SqliteStore(db)
    restart_runner = OneTaskRunner(tmp_path / "workspaces", allowed_commands={command})
    result = _application(reopened, restart_runner).run_executable("e")

    assert result.gate_status == "PASS"
    assert restart_runner.calls == 0
    assert reopened.budget_snapshot("e")["settled_total"] == 200
    reopened.close()


def test_crash_after_finalize_recovers_evaluation_without_duplicate(tmp_path) -> None:
    class CrashAfterFinalizeStore(SqliteStore):
        def finalize_trial(self, trial_id, status, actual_cost):
            super().finalize_trial(trial_id, status, actual_cost)
            if status == "SUCCEEDED":
                raise SimulatedCrash()

    db = tmp_path / "after-finalize.sqlite"
    store, _, command = _setup(db, CrashAfterFinalizeStore)
    runner = OneTaskRunner(tmp_path / "workspaces", allowed_commands={command})
    with pytest.raises(SimulatedCrash):
        _application(store, runner).run_executable("e")
    store.close()

    reopened = SqliteStore(db)
    restart_runner = OneTaskRunner(tmp_path / "workspaces", allowed_commands={command})
    result = _application(reopened, restart_runner).run_executable("e")

    assert result.gate_status == "PASS"
    assert restart_runner.calls == 0
    reopened.close()


def test_crash_during_evaluation_save_recovers_without_duplicate(tmp_path) -> None:
    class CrashEvaluationSaveStore(SqliteStore):
        def save_evaluation(self, experiment_id, candidate_hash, report):
            raise SimulatedCrash()

    db = tmp_path / "evaluation-save.sqlite"
    store, _, command = _setup(db, CrashEvaluationSaveStore)
    runner = OneTaskRunner(tmp_path / "workspaces", allowed_commands={command})
    with pytest.raises(SimulatedCrash):
        _application(store, runner).run_executable("e")
    store.close()

    reopened = SqliteStore(db)
    restart_runner = OneTaskRunner(tmp_path / "workspaces", allowed_commands={command})
    result = _application(reopened, restart_runner).run_executable("e")

    assert result.gate_status == "PASS"
    assert restart_runner.calls == 0
    reopened.close()


def test_crash_during_promotion_recovers_without_duplicate(tmp_path) -> None:
    class CrashPromotionStore(SqliteStore):
        def __init__(self, path) -> None:
            super().__init__(path)
            self.arm_promotion_crash = False

        def promote(self, candidate_hash, evaluated_hash, expected_generation):
            if self.arm_promotion_crash:
                self.arm_promotion_crash = False
                raise SimulatedCrash()
            return super().promote(candidate_hash, evaluated_hash, expected_generation)

    db = tmp_path / "promotion.sqlite"
    store, _, command = _setup(db, CrashPromotionStore)
    store.arm_promotion_crash = True
    runner = OneTaskRunner(tmp_path / "workspaces", allowed_commands={command})
    with pytest.raises(SimulatedCrash):
        _application(store, runner).run_executable("e")
    store.close()

    reopened = SqliteStore(db)
    restart_runner = OneTaskRunner(tmp_path / "workspaces", allowed_commands={command})
    result = _application(reopened, restart_runner).run_executable("e")

    assert result.gate_status == "PASS"
    assert result.promoted
    assert restart_runner.calls == 0
    reopened.close()


def test_crash_after_promotion_does_not_reexecute(tmp_path) -> None:
    class CrashAfterPromotionStore(SqliteStore):
        def __init__(self, path) -> None:
            super().__init__(path)
            self.arm_promotion_crash = False

        def promote(self, candidate_hash, evaluated_hash, expected_generation):
            updated = super().promote(candidate_hash, evaluated_hash, expected_generation)
            if self.arm_promotion_crash:
                self.arm_promotion_crash = False
                raise SimulatedCrash()
            return updated

    db = tmp_path / "after-promotion.sqlite"
    store, _, command = _setup(db, CrashAfterPromotionStore)
    store.arm_promotion_crash = True
    runner = OneTaskRunner(tmp_path / "workspaces", allowed_commands={command})
    with pytest.raises(SimulatedCrash):
        _application(store, runner).run_executable("e")
    store.close()

    reopened = SqliteStore(db)
    restart_runner = OneTaskRunner(tmp_path / "workspaces", allowed_commands={command})
    result = _application(reopened, restart_runner).run_executable("e")

    assert result.gate_status == "PASS"
    assert result.resumed
    assert not result.promoted
    assert restart_runner.calls == 0
    assert reopened.active() == result.candidate_hash
    reopened.close()


def test_candidate_dispatch_error_is_held_without_duplicate_execution(tmp_path) -> None:
    class BrokenCandidateRunner(OneTaskRunner):
        def run(self, request):
            if request.config["model_ref"] == "candidate":
                raise ConnectionResetError("response lost")
            return super().run(request)

    store, _, command = _setup(tmp_path / "dispatch-error.sqlite")
    runner = BrokenCandidateRunner(tmp_path / "workspaces", allowed_commands={command})
    application = _application(store, runner)

    first = application.run_executable("e")
    assert first.gate_status == "INCONCLUSIVE"
    calls_after_failure = runner.calls
    second = application.run_executable("e")

    assert second.resumed
    assert second.gate_status == "INCONCLUSIVE"
    assert runner.calls == calls_after_failure
    store.close()
