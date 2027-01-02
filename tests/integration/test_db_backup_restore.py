"""P08 evidence: file-level SQLite backup/restore mid-run, then resume.

The existing recovery suites (``test_executable_recovery.py``,
``test_start_failure_recovery.py``) crash a store subclass mid-operation and
reopen *the same* database file.  These tests cover a different boundary: the
run is interrupted mid-flight, the database file is copied with
``shutil.copy`` (backup), the original is retired to a separate path (loss),
the copy is restored to the original path, and ``experiment run`` resumes from
the restored file.  The assertions target what backup/restore can break:

(a) no duplicated work — trials and per-task dispatches are not repeated and
    idempotency keys / settled totals stay consistent;
(b) settlement/reservation consistency — settlements recorded before the
    backup survive the restore, and the open/unknown reservations left at the
    interruption point are still reconciled (or still held) correctly;
(c) promotion/deployment — CAS promotion works on the restored database.

The backups are captured while the store connection is still open, at points
where no write transaction is active (rollback-journal mode, every store
method commits), so the copied file is a quiescent, consistent snapshot.
Fake backends only (local sandbox + allowlisted trivial command); no live
calls, no network.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from optimizer_platform.bootstrap.experiment_runner import ExperimentRunner
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.execution import NOT_APPLICABLE, CostBreakdown
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore
from optimizer_platform.integrations.sandboxes.local import LocalSandboxRunner
from optimizer_platform.modules.registry.domain import PromotionConflict


class SimulatedCrash(BaseException):
    """Interrupts a run at an arbitrary committed point (runners do not catch
    BaseException, so the interruption escapes exactly like a real crash)."""


def _command() -> tuple[str, ...]:
    return (sys.executable, "-c", "pass")


class RecordingRunner(LocalSandboxRunner):
    """Local runner that records every dispatch as ``(model_ref, task_id)``."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.dispatches: list[tuple[str, str]] = []

    def run(self, request):
        result = super().run(request)
        self.dispatches.append((request.config["model_ref"], request.task["task_id"]))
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


class UncertainRunner(RecordingRunner):
    """Candidate dispatch returns an uncertain outcome (billing unknown)."""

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


class BackupBeforeCandidateStore(SqliteStore):
    """Snapshot the file between the baseline and candidate phases, then crash.

    The hook fires *before* ``reserve_trial`` writes anything, so no write
    transaction is open: the copy captures a quiescent, fully committed file
    (baseline settled, candidate phase untouched).
    """

    def __init__(self, path, backup_path) -> None:
        super().__init__(path)
        self._db_path = Path(path)
        self.backup_path = Path(backup_path)
        self.snapshot_taken = False

    def reserve_trial(self, **kwargs):
        if not self.snapshot_taken:
            self.snapshot_taken = True
            shutil.copy(self._db_path, self.backup_path)
            raise SimulatedCrash()
        return super().reserve_trial(**kwargs)


class BackupMidSettlementStore(SqliteStore):
    """Backup after the candidate's combined execution is persisted, before
    settlement.  The interruption point is exactly mid-settlement: the
    candidate trial is RUNNING with an open reservation, the execution
    evidence is already committed, and the baseline is settled.
    """

    def __init__(self, path, backup_path) -> None:
        super().__init__(path)
        self._db_path = Path(path)
        self.backup_path = Path(backup_path)
        self.crash_armed = False

    def save_execution(self, experiment_id, result):
        super().save_execution(experiment_id, result)
        # Combined task results carry a list output; subtask results do not.
        combined_candidate = isinstance(result.output, list) and not (
            result.idempotency_key.startswith("baseline:")
        )
        if self.crash_armed and combined_candidate:
            self.crash_armed = False
            shutil.copy(self._db_path, self.backup_path)
            raise SimulatedCrash()


def _setup(path, store: SqliteStore, task_count: int) -> dict:
    command = _command()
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
    assert spec is not None
    store.promote(spec["baseline_hash"], spec["baseline_hash"], 0)
    return spec


def _application(store, runner):
    return ExperimentRunner(
        store=store,
        runner=runner,
        evaluator=PassEvaluator(),
        budget=store,
        registry=store,
        events=store,
    )


def _retire_and_restore(db: Path, backup: Path, retired: Path) -> None:
    """Simulate loss of the original database and restore the backup copy.

    The original is retired to a separate path (it is gone from the original
    location), then the backup copy is restored to the original path.
    """
    os.replace(db, retired)
    shutil.copy(backup, db)


def _assert_backup_is_consistent(backup: Path) -> None:
    conn = sqlite3.connect(f"file:{backup}?mode=ro", uri=True)
    try:
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    finally:
        conn.close()


def test_backup_between_phases_restore_resume_does_not_duplicate_work(tmp_path) -> None:
    db = tmp_path / "backup-restore.sqlite"
    backup = tmp_path / "backup.sqlite"
    retired = tmp_path / "retired-original.sqlite"
    command = _command()
    store = BackupBeforeCandidateStore(db, backup)
    spec = _setup(db, store, task_count=2)
    runner = RecordingRunner(tmp_path / "workspaces", allowed_commands={command})

    with pytest.raises(SimulatedCrash):
        _application(store, runner).run_executable("e")

    # State at the interruption: baseline fully settled, candidate untouched.
    assert runner.dispatches == [("base", "t1"), ("base", "t2")]
    assert store.list_trials("e") == []
    at_crash = store.budget_snapshot("e")
    assert at_crash["settled_total"] == 200  # two baseline tasks x 100
    assert at_crash["open_total"] == 0
    assert len(at_crash["settled_reservations"]) == 1
    baseline_reservation = at_crash["settled_reservations"][0]
    store.close()

    # The mid-run copy is a consistent standalone database file.
    _assert_backup_is_consistent(backup)

    # Lose the original; restore the backup copy to the original path.
    _retire_and_restore(db, backup, retired)
    assert retired.exists() and db.exists()

    reopened = SqliteStore(db)
    resumed_runner = RecordingRunner(
        tmp_path / "workspaces", allowed_commands={command}
    )
    result = _application(reopened, resumed_runner).run_executable("e")

    # (a) No duplicated work: the baseline is not re-executed and the
    # candidate runs exactly once per task on the restored database.
    assert resumed_runner.dispatches == [("candidate", "t1"), ("candidate", "t2")]
    trials = reopened.list_trials("e")
    assert len(trials) == 1
    trial = trials[0]
    assert trial["status"] == "SUCCEEDED"
    assert trial["attempt"] == 1
    expected_key = f"e:{trial['candidate_hash']}:r1:1"
    assert trial["idempotency_key"] == expected_key
    assert reopened.completed_idempotency_keys("e") == {expected_key}
    after = reopened.budget_snapshot("e")
    assert after["settled_total"] == 400  # baseline 200 + candidate 200
    assert after["open_total"] == 0
    # The settlement recorded before the backup survived the restore.
    assert baseline_reservation in after["settled_reservations"]
    assert len(after["settled_reservations"]) == 2
    # Evidence of both phases exists exactly once.
    baseline_key = f"baseline:{spec['baseline_hash']}:r1:env-1"
    assert reopened.get_execution(baseline_key) is not None
    assert reopened.get_execution(expected_key) is not None

    # (c) CAS promotion works on the restored database.
    assert result.gate_status == "PASS"
    assert result.promoted
    candidate_hash = trial["candidate_hash"]
    assert reopened.active() == candidate_hash
    deployment = reopened.load_deployment()
    assert deployment.generation == 2  # baseline bootstrap (1) + candidate (2)
    assert deployment.active_hash == candidate_hash
    promotions = reopened.list_promotions()
    assert promotions[-1]["generation"] == 2
    assert promotions[-1]["to_hash"] == candidate_hash
    with pytest.raises(PromotionConflict):
        # A stale expected generation must still conflict on the restored DB.
        reopened.promote(candidate_hash, candidate_hash, 0)
    reopened.close()


def test_backup_mid_settlement_restore_reconciles_open_reservation(tmp_path) -> None:
    db = tmp_path / "mid-settlement.sqlite"
    backup = tmp_path / "mid-settlement-backup.sqlite"
    retired = tmp_path / "mid-settlement-retired.sqlite"
    command = _command()
    store = BackupMidSettlementStore(db, backup)
    store.crash_armed = True
    _setup(db, store, task_count=1)
    runner = RecordingRunner(tmp_path / "workspaces", allowed_commands={command})

    with pytest.raises(SimulatedCrash):
        _application(store, runner).run_executable("e")

    # State at the interruption (mid-settlement): candidate trial RUNNING with
    # an open reservation; execution evidence already persisted; baseline
    # settled.
    assert runner.dispatches == [("base", "t1"), ("candidate", "t1")]
    trials = store.list_trials("e")
    assert len(trials) == 1
    assert trials[0]["status"] == "RUNNING"
    at_crash = store.budget_snapshot("e")
    assert at_crash["settled_total"] == 100
    assert at_crash["open_total"] == 1_000
    assert at_crash["open_reservations"] == [trials[0]["reservation_id"]]
    assert len(at_crash["settled_reservations"]) == 1
    baseline_reservation = at_crash["settled_reservations"][0]
    store.close()

    _assert_backup_is_consistent(backup)
    _retire_and_restore(db, backup, retired)

    reopened = SqliteStore(db)
    resumed_runner = RecordingRunner(
        tmp_path / "workspaces", allowed_commands={command}
    )
    result = _application(reopened, resumed_runner).run_executable("e")

    # (b) The open reservation left at the interruption point is reconciled
    # on the restored database without repeating any external call.
    assert resumed_runner.dispatches == []
    trials = reopened.list_trials("e")
    assert len(trials) == 1
    assert trials[0]["status"] == "SUCCEEDED"
    assert trials[0]["actual_cost"] == 100
    after = reopened.budget_snapshot("e")
    assert after["settled_total"] == 200
    assert after["open_total"] == 0
    assert after["open_reservations"] == []
    # The baseline settlement recorded before the backup survived the restore.
    assert baseline_reservation in after["settled_reservations"]
    assert len(after["settled_reservations"]) == 2

    # (c) Promotion still works after reconciliation on the restored database.
    assert result.gate_status == "PASS"
    assert result.promoted
    assert reopened.active() == trials[0]["candidate_hash"]
    assert reopened.load_deployment().generation == 2
    reopened.close()


def test_backup_with_unknown_reservation_restore_keeps_hold(tmp_path) -> None:
    db = tmp_path / "unknown-reservation.sqlite"
    backup = tmp_path / "unknown-reservation-backup.sqlite"
    retired = tmp_path / "unknown-reservation-retired.sqlite"
    command = _command()
    store = SqliteStore(db)
    _setup(db, store, task_count=1)
    runner = UncertainRunner(tmp_path / "workspaces", allowed_commands={command})

    first = _application(store, runner).run_executable("e")
    assert first.gate_status == "INCONCLUSIVE"
    assert runner.dispatches == [("base", "t1"), ("candidate", "t1")]

    # Held state at the interruption point: baseline settled, candidate
    # reservation still open and marked unknown.
    at_hold = store.budget_snapshot("e")
    assert at_hold["settled_total"] == 100
    assert at_hold["open_total"] == 1_000
    assert len(at_hold["unknown_reservations"]) == 1
    assert store.list_trials("e")[0]["status"] == "EXECUTION_UNCERTAIN"

    # File-level backup while the process still holds the database open.
    shutil.copy(db, backup)
    _assert_backup_is_consistent(backup)
    store.close()
    _retire_and_restore(db, backup, retired)

    reopened = SqliteStore(db)
    resumed_runner = RecordingRunner(
        tmp_path / "workspaces", allowed_commands={command}
    )
    second = _application(reopened, resumed_runner).run_executable("e")

    # (b) The unknown reservation survives the restore as a hold: it is not
    # silently settled, and the uncertain candidate is not re-dispatched.
    assert second.resumed
    assert second.gate_status == "INCONCLUSIVE"
    assert resumed_runner.dispatches == []
    after = reopened.budget_snapshot("e")
    assert after["settled_total"] == at_hold["settled_total"]
    assert after["open_total"] == at_hold["open_total"]
    assert after["unknown_reservations"] == at_hold["unknown_reservations"]
    assert reopened.list_trials("e")[0]["status"] == "EXECUTION_UNCERTAIN"
    reopened.close()
