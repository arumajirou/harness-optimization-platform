"""F05 (Issue #19) evidence: accounting fault-injection suite.

Reserves, dispatch, settlement, faults and restarts are permuted on a
temporary database, and the capacity limit is reached as well.  Explicit
postconditions are asserted (balances, settled_total, open/unknown
reservations, trial status, deployment generation) instead of exception
strings alone; where the existing behaviour is already correct the test is
a regression record (no implementation is broken to manufacture a Red).

Fault-point table (boundary x fault -> test):

| # | boundary   | fault                                  | test                                                        | kind |
|---|------------|----------------------------------------|-------------------------------------------------------------|------|
| 1 | reserve    | SQLITE_FULL (max_page_count fill)      | test_sqlite_full_reserve_trial_rolls_back_entire_transaction | new  |
| 2 | reserve    | process interruption after commit      | test_crash_after_reserve_resume_holds_for_reconciliation    | new  |
| 3 | dispatch   | process interruption (phase boundary)  | test_db_backup_restore.py::..._does_not_duplicate_work      | reuse|
| 4 | settle     | double settlement                      | test_double_settlement_rejected_and_counted_once            | new  |
| 5 | settle     | unknown billing (hold)                 | test_unknown_billing_hold_keeps_reservation_and_blocks_new  | new  |
| 5b| settle     | unknown billing across restore         | test_db_backup_restore.py::..._restore_keeps_hold           | reuse|
| 6 | settle     | over-limit actual (debt record)        | test_over_limit_settlement_records_debt_and_suppresses_new  | new  |
| 7 | settle     | SQLITE_FULL                            | test_sqlite_full_settle_leaves_reservation_open             | new  |
| 8 | settle     | process interruption mid-settlement    | test_db_backup_restore.py::..._reconciles_open_reservation  | reuse|
| 9 | promotion  | SQLITE_FULL (generation invariant)     | test_sqlite_full_promote_leaves_generation_unchanged        | new  |
| 10| capacity   | capacity limit reached (large write)   | test_capacity_limit_large_write_rolls_back                  | new  |
| 11| old DB     | two-column-missing reload/migration    | test_legacy_two_column_db_reload_readable_and_idempotent    | new  |
| 12| concurrency| concurrent reserve/settle              | test_concurrent_reservations_and_settlements_keep_budget     | new  |
| 13| backup     | stale backup restore after progress    | test_old_backup_restore_after_progress_does_not_duplicate   | new  |
| 14| whole flow | Hypothesis operation sequences         | test_hypothesis_budget_operation_sequences_preserve_invariants| new |

OS-side disk exhaustion is deliberately NOT attempted: SQLITE_FULL is
reproduced only through ``PRAGMA max_page_count`` on the temporary database
(never by filling the OS disk), and the two result classes are recorded
separately in ``var/runs/acceptance-followup-20261228/f05-report.md``
(existing-process no-harm policy).

Hypothesis is a hard dependency of this file (pinned ``hypothesis==6.179.0``
in the CI jobs that run the suite, same pip-pin convention as F04's
ruff/mypy): there is no ``importorskip``, so a missing Hypothesis is a
visible collection error, never an unintended skip (skip != PASS).
"""

from __future__ import annotations

import sqlite3
import tempfile
import threading
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from test_db_backup_restore import (
    BackupBeforeCandidateStore,
    RecordingRunner,
    SimulatedCrash,
    _application,
    _assert_backup_is_consistent,
    _command,
    _retire_and_restore,
    _setup,
)

from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.events import Event
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore
from optimizer_platform.modules.experiments.domain import BudgetError

# The page limit is only ever set on the temporary database connection of the
# test itself; 0/unlimited is not accepted by SQLite, so recovery uses a large
# explicit value instead.
_UNLIMITED_PAGE_COUNT = 10**7


def _simple_experiment(store: SqliteStore, limit: int = 1_000) -> dict[str, Any]:
    store.create_experiment(
        experiment_id="e",
        baseline={"model_ref": "base"},
        candidate={"model_ref": "cand"},
        budget_limit=limit,
        quality_floor=0.5,
        tolerance=0.0,
        min_samples=2,
        baseline_quality=1.0,
        candidate_quality=1.0,
    )
    return store.get_experiment("e")  # type: ignore[return-value]


def _last_leaf(store: SqliteStore, table: str) -> tuple[int, int]:
    """Return ``(unused, mx_payload)`` of the table's last leaf page (dbstat)."""

    rows = store._conn.execute(
        "SELECT pagetype, unused, mx_payload FROM dbstat WHERE name = ? ORDER BY pageno",
        (table,),
    ).fetchall()
    leaves = [row for row in rows if row[0] == "leaf"]
    assert leaves, f"table {table} has no leaf page"
    return leaves[-1][1], leaves[-1][2]


def _fill_table(store: SqliteStore, table: str, add_row: Any) -> int:
    """Append rows until the last leaf page cannot fit another row of the table.

    The next insert then deterministically needs a new page, so freezing
    ``max_page_count`` at the current page count reproduces SQLITE_FULL on
    that write (probe-measured: unused < mx_payload).  Only the temporary
    database is affected; the OS disk is never filled.
    """

    count = 0
    while True:
        count += 1
        add_row()
        unused, mx_payload = _last_leaf(store, table)
        if unused < mx_payload:
            return count


def _freeze(store: SqliteStore) -> None:
    pages = store._conn.execute("PRAGMA page_count").fetchone()[0]
    store._conn.execute(f"PRAGMA max_page_count={pages}")


def _unfreeze(store: SqliteStore) -> None:
    store._conn.execute(f"PRAGMA max_page_count={_UNLIMITED_PAGE_COUNT}")


# --- row 4: double settlement ------------------------------------------------


def test_double_settlement_rejected_and_counted_once(tmp_path: Path) -> None:
    store = SqliteStore(tmp_path / "double-settle.sqlite")
    _simple_experiment(store, limit=1_000)
    reservation = store.reserve("e", 100)

    store.settle(reservation, 100)
    with pytest.raises(BudgetError, match="unknown or already-settled reservation"):
        store.settle(reservation, 100)

    snapshot = store.budget_snapshot("e")
    assert snapshot["settled_total"] == 100  # counted exactly once
    assert snapshot["open_total"] == 0
    assert reservation not in snapshot["open_reservations"]
    assert reservation in snapshot["settled_reservations"]
    store.close()


# --- row 5: unknown billing hold suppresses new reservations ------------------


def test_unknown_billing_hold_keeps_reservation_and_blocks_new_reservations(
    tmp_path: Path,
) -> None:
    store = SqliteStore(tmp_path / "unknown-hold.sqlite")
    _simple_experiment(store, limit=1_000)
    reservation = store.reserve("e", 900)

    store.settle(reservation, None)  # uncertain outcome: keep the reservation
    snapshot = store.budget_snapshot("e")
    assert snapshot["open_total"] == 900  # held, not released as free
    assert snapshot["settled_total"] == 0
    assert reservation in snapshot["unknown_reservations"]

    # The held reservation keeps consuming the budget: a new reservation is
    # suppressed while the unknown cost is unresolved.
    with pytest.raises(BudgetError, match="reservation exceeds budget limit"):
        store.reserve("e", 101)

    store.hold_unknown(reservation)  # idempotent hold
    assert store.budget_snapshot("e")["unknown_reservations"] == [reservation]
    store.close()


# --- row 6: over-limit actual is recorded as debt, new reservations stop ------


def test_over_limit_settlement_records_debt_and_suppresses_new_reservations(
    tmp_path: Path,
) -> None:
    store = SqliteStore(tmp_path / "debt.sqlite")
    _simple_experiment(store, limit=100)
    first = store.reserve("e", 80)
    second = store.reserve("e", 20)

    # Measured overage: actual 90 > reserved 80 and the settlement would
    # exceed the limit (0 + 90 + 20 open > 100).
    with pytest.raises(
        BudgetError, match="actual cost exceeds experiment budget limit"
    ):
        store.settle(first, 90)

    snapshot = store.budget_snapshot("e")
    # The overage is recorded as debt without truncation: reserved 80 stays
    # held and the unpayable excess 90 - 80 = 10 is on the books (held 80 +
    # debt 10 == measured 90; nothing is silently dropped).
    assert snapshot["debt_total"] == 10
    assert snapshot["debts"] == {first: 10}
    # Both reservations stay held (the failed settlement is not discarded).
    assert set(snapshot["open_reservations"]) == {first, second}
    assert snapshot["settled_total"] == 0
    # New reservations are suppressed: the open total already equals the limit.
    with pytest.raises(BudgetError, match="reservation exceeds budget limit"):
        store.reserve("e", 1)
    store.close()


def test_debt_displayed_in_budget_snapshot_and_cleared_on_later_settle(
    tmp_path: Path,
) -> None:
    store = SqliteStore(tmp_path / "debt-display.sqlite")
    _simple_experiment(store, limit=100)
    held = store.reserve("e", 80)
    blocker = store.reserve("e", 20)

    with pytest.raises(
        BudgetError, match="actual cost exceeds experiment budget limit"
    ):
        store.settle(held, 90)  # debt 10 on `held`
    assert store.budget_snapshot("e")["debts"] == {held: 10}

    # An unknown billing mark on top does not erase the accounting debt.
    store.settle(held, None)
    assert store.budget_snapshot("e")["debt_total"] == 10

    # Releasing the blocker opens headroom; a later in-limit settlement of
    # `held` clears its debt (the debt was a rejection artefact, not a cost).
    store.release_reservation(blocker)
    store.settle(held, 50)
    snapshot = store.budget_snapshot("e")
    assert snapshot["settled_total"] == 50
    assert snapshot["debt_total"] == 0
    assert snapshot["debts"] == {}
    store.close()


# --- row 1: SQLITE_FULL at reserve_trial -------------------------------------


def test_sqlite_full_reserve_trial_rolls_back_entire_transaction(
    tmp_path: Path,
) -> None:
    store = SqliteStore(tmp_path / "full-reserve.sqlite")
    _simple_experiment(store, limit=10**12)
    padded = _fill_table(store, "budget_reservations", lambda: store.reserve("e", 1))
    before = store.budget_snapshot("e")
    assert before["open_total"] == padded

    _freeze(store)
    try:
        with pytest.raises(sqlite3.OperationalError, match="database or disk is full"):
            store.reserve_trial(
                experiment_id="e",
                amount_micro_usd=100,
                trial_id="t-full",
                candidate_hash="cand-hash",
                task_revision="r1",
                environment_revision="env-1",
                attempt=1,
                idempotency_key="k-full",
            )
        # The failed transaction leaves no partial state anywhere.
        after = store.budget_snapshot("e")
        assert after["open_total"] == before["open_total"]
        assert after["open_reservations"] == before["open_reservations"]
        assert store.list_trials("e") == []
        assert store.get_execution_intent("k-full") is None
        assert store._conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    finally:
        _unfreeze(store)

    # The database is writable again once the artificial limit is lifted.
    store.reserve_trial(
        experiment_id="e",
        amount_micro_usd=100,
        trial_id="t-ok",
        candidate_hash="cand-hash",
        task_revision="r1",
        environment_revision="env-1",
        attempt=1,
        idempotency_key="k-ok",
    )
    assert len(store.list_trials("e")) == 1
    store.close()


# --- row 7: SQLITE_FULL at settle --------------------------------------------


def test_sqlite_full_settle_leaves_reservation_open(tmp_path: Path) -> None:
    store = SqliteStore(tmp_path / "full-settle.sqlite")
    _simple_experiment(store, limit=10**12)

    def add_settlement_row() -> None:
        reservation = store.reserve("e", 1)
        store.settle(reservation, 1)

    padded = _fill_table(store, "budget_settlement_rows", add_settlement_row)
    target = store.reserve("e", 1)
    before = store.budget_snapshot("e")
    assert before["settled_total"] == padded
    assert before["open_reservations"] == [target]

    _freeze(store)
    try:
        with pytest.raises(sqlite3.OperationalError, match="database or disk is full"):
            store.settle(target, 1)
        # No partial settlement: totals unchanged and the reservation is still
        # open with no actual cost recorded.
        after = store.budget_snapshot("e")
        assert after == before
        details = store._conn.execute(
            "SELECT actual_cost, unknown FROM budget_reservation_details WHERE reservation_id = ?",
            (target,),
        ).fetchone()
        assert details == (None, 0)
    finally:
        _unfreeze(store)

    store.settle(target, 1)
    assert store.budget_snapshot("e")["settled_total"] == padded + 1
    store.close()


# --- row 9: SQLITE_FULL at promotion (generation invariant) -------------------


def test_sqlite_full_promote_leaves_generation_unchanged(tmp_path: Path) -> None:
    store = SqliteStore(tmp_path / "full-promote.sqlite")
    spec = _simple_experiment(store, limit=1_000)
    store.save_evaluation(
        "e",
        spec["candidate_hash"],
        EvaluationReport(
            quality=1.0,
            gate_status="PASS",
            baseline_hash=spec["baseline_hash"],
            candidate_hash=spec["candidate_hash"],
            task_revision="r1",
            environment_revision="env-1",
            evidence_id="ev-1",
        ),
    )
    store.promote(spec["baseline_hash"], spec["baseline_hash"], 0)  # bootstrap gen 1

    _fill_table(
        store,
        "promotions",
        lambda: store.record_promotion(1, "promote", "y" * 64, "z" * 64),
    )
    deployment_before = store.load_deployment()
    promotions_before = store.list_promotions()
    assert deployment_before.generation == 1

    _freeze(store)
    try:
        with pytest.raises(sqlite3.OperationalError, match="database or disk is full"):
            store.promote(spec["candidate_hash"], spec["candidate_hash"], 1)
        # No promotion in an intermediate state: CAS generation, active hash
        # and promotion history are untouched by the failed transaction.
        deployment_after = store.load_deployment()
        assert deployment_after.generation == deployment_before.generation
        assert deployment_after.active_hash == deployment_before.active_hash
        assert store.list_promotions() == promotions_before
        assert store._conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    finally:
        _unfreeze(store)

    store.promote(spec["candidate_hash"], spec["candidate_hash"], 1)
    assert store.load_deployment().generation == 2
    store.close()


# --- row 10: capacity limit reached by a large write --------------------------


def test_capacity_limit_large_write_rolls_back(tmp_path: Path) -> None:
    store = SqliteStore(tmp_path / "capacity.sqlite")
    _simple_experiment(store, limit=1_000)
    _freeze(store)
    try:
        with pytest.raises(sqlite3.OperationalError, match="database or disk is full"):
            store.record_event(
                Event(experiment_id="e", kind="big", payload={"blob": "x" * 1_000_000})
            )
        assert store.list_events("e") == []
        assert store._conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    finally:
        _unfreeze(store)
    store.record_event(
        Event(experiment_id="e", kind="small", payload={"blob": "x" * 10})
    )
    assert len(store.list_events("e")) == 1
    store.close()


# --- row 2: process interruption after reserve_trial commit -------------------


class CrashAfterReserveStore(SqliteStore):
    """Crash exactly after ``reserve_trial`` committed, before dispatch."""

    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self._armed = True

    def reserve_trial(self, **kwargs: Any) -> str:
        reservation_id = super().reserve_trial(**kwargs)
        if self._armed:
            self._armed = False
            raise SimulatedCrash()
        return reservation_id


def test_crash_after_reserve_resume_holds_for_reconciliation(tmp_path: Path) -> None:
    db = tmp_path / "crash-reserve.sqlite"
    store = CrashAfterReserveStore(db)
    _setup(db, store, task_count=1)
    runner = RecordingRunner(tmp_path / "ws-crash", allowed_commands={_command()})

    with pytest.raises(SimulatedCrash):
        _application(store, runner).run_executable("e")

    # At the crash: baseline settled, candidate trial RUNNING with its
    # reservation open, exactly one baseline dispatch.
    assert runner.dispatches == [("base", "t1")]
    at_crash = store.budget_snapshot("e")
    assert at_crash["settled_total"] == 100
    assert at_crash["open_total"] == 1_000
    assert len(store.list_trials("e")) == 1
    assert store.list_trials("e")[0]["status"] == "RUNNING"

    # Resume on the same store: the un-dispatched candidate is held for
    # reconciliation - no re-dispatch, no second reservation, no settlement.
    resumed_runner = RecordingRunner(
        tmp_path / "ws-resume", allowed_commands={_command()}
    )
    result = _application(store, resumed_runner).run_executable("e")
    assert result.gate_status == "INCONCLUSIVE"
    assert "execution_reconciliation_required" in result.reasons
    assert resumed_runner.dispatches == []
    after = store.budget_snapshot("e")
    assert after["settled_total"] == 100
    assert after["open_total"] == 1_000  # the single reservation is still held
    assert store.list_trials("e")[0]["status"] == "RUNNING"  # never promoted mid-state
    store.close()


# --- row 11: legacy two-column-missing DB reload ------------------------------

_LEGACY_DB_SCHEMA = """
CREATE TABLE deployments (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    active_hash TEXT, previous_hash TEXT, generation INTEGER NOT NULL
);
CREATE TABLE trials (
    trial_id TEXT PRIMARY KEY, experiment_id TEXT NOT NULL,
    candidate_hash TEXT NOT NULL, task_revision TEXT NOT NULL,
    attempt INTEGER NOT NULL, idempotency_key TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL, reserved_cost INTEGER NOT NULL, actual_cost INTEGER
);
CREATE TABLE experiments (
    experiment_id TEXT PRIMARY KEY, baseline_hash TEXT NOT NULL,
    candidate_hash TEXT NOT NULL, budget_limit INTEGER NOT NULL,
    quality_floor REAL NOT NULL, tolerance REAL NOT NULL,
    min_samples INTEGER NOT NULL, baseline_quality REAL NOT NULL,
    candidate_quality REAL NOT NULL, cost_known INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'CREATED'
);
CREATE TABLE budget_reservations (
    reservation_id TEXT PRIMARY KEY, experiment_id TEXT NOT NULL,
    amount_micro_usd INTEGER NOT NULL, settled INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE budget_settlements (
    experiment_id TEXT PRIMARY KEY, settled_total INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE candidates (
    content_hash TEXT PRIMARY KEY, payload TEXT NOT NULL, created_at TEXT NOT NULL
);
"""

_LEGACY_ROWS = """
INSERT INTO deployments VALUES (1, 'base-hash', NULL, 1);
INSERT INTO trials VALUES ('t-old', 'e', 'cand-hash', 'r1', 1, 'key-old', 'RUNNING', 100, NULL);
INSERT INTO experiments VALUES ('e', 'base-hash', 'cand-hash', 1000, 0.5, 0.0, 2, 1.0, 1.0, 1, 'CREATED');
INSERT INTO budget_reservations VALUES ('r-old', 'e', 100, 0);
INSERT INTO budget_settlements VALUES ('e', 50);
"""


def test_legacy_two_column_db_reload_readable_and_idempotent(tmp_path: Path) -> None:
    db = tmp_path / "legacy.sqlite"
    conn = sqlite3.connect(db)
    conn.executescript(_LEGACY_DB_SCHEMA + _LEGACY_ROWS)
    conn.commit()
    conn.close()

    # First reload: the ALTER guard adds the two missing columns; the old
    # trial stays readable and the missing values are NULL (never guessed).
    store = SqliteStore(db)
    trials = store.list_trials("e")
    assert len(trials) == 1
    assert trials[0]["trial_id"] == "t-old"
    assert trials[0]["reservation_id"] is None
    assert trials[0]["environment_revision"] is None
    snapshot = store.budget_snapshot("e")
    assert snapshot["open_total"] == 100  # balance preserved
    assert snapshot["settled_total"] == 50
    assert snapshot["open_reservations"] == ["r-old"]
    assert store.load_deployment().generation == 1  # generation preserved
    # A never-finalized old trial is readable but not auto-replayable.
    assert store.completed_idempotency_keys("e") == set()
    assert store._conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    store.close()

    # Second reload: migrating twice keeps counts, balance and generation.
    store2 = SqliteStore(db)
    assert len(store2.list_trials("e")) == 1
    assert store2.budget_snapshot("e") == snapshot
    assert store2.load_deployment().generation == 1
    store2.close()


# --- row 12: concurrent reservations and settlements --------------------------


def test_concurrent_reservations_and_settlements_keep_budget(tmp_path: Path) -> None:
    db = tmp_path / "concurrent.sqlite"
    limit = 1_000
    store_a = SqliteStore(db)
    _simple_experiment(store_a, limit=limit)
    store_b = SqliteStore(db)  # second connection on the same file

    barrier = threading.Barrier(4)
    results: list[list[str]] = []
    results_lock = threading.Lock()

    def worker(store: SqliteStore) -> None:
        barrier.wait(timeout=30)
        local: list[str] = []
        for _ in range(3):
            try:
                local.append(store.reserve("e", 300))
            except BudgetError:
                pass
        with results_lock:
            results.append(local)

    threads = [
        threading.Thread(target=worker, args=(store,))
        for store in (store_a, store_a, store_b, store_b)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    reserved = [reservation_id for local in results for reservation_id in local]
    # Whichever interleaving won, at most floor(limit / 300) = 3 reservations
    # can exist, every accepted one is durable and unique.
    assert len(reserved) == 3
    assert len(set(reserved)) == 3
    snapshot = store_a.budget_snapshot("e")
    assert sorted(snapshot["open_reservations"]) == sorted(reserved)
    assert snapshot["open_total"] == 900 <= limit

    # Concurrent settlement of all three: each in-limit settlement must pass
    # and the second settlement of the same reservation must be rejected.
    settle_barrier = threading.Barrier(3)

    def settler(store: SqliteStore, reservation_id: str) -> None:
        settle_barrier.wait(timeout=30)
        store.settle(reservation_id, 300)

    settle_threads = [
        threading.Thread(target=settler, args=(store_a, reservation_id))
        for reservation_id in reserved
    ]
    for thread in settle_threads:
        thread.start()
    for thread in settle_threads:
        thread.join(timeout=60)

    settled = store_a.budget_snapshot("e")
    assert settled["settled_total"] == 900 <= limit  # no double settlement
    assert settled["open_total"] == 0
    for reservation_id in reserved:
        with pytest.raises(BudgetError, match="unknown or already-settled reservation"):
            store_a.settle(reservation_id, 300)
    assert store_a.budget_snapshot("e")["settled_total"] == 900
    assert store_a._conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    store_a.close()
    store_b.close()


# --- row 13: stale backup restore after the live DB progressed ----------------


def test_old_backup_restore_after_progress_does_not_duplicate_work(
    tmp_path: Path,
) -> None:
    db = tmp_path / "old-backup.sqlite"
    backup = tmp_path / "old-backup.sqlite.bak"
    retired = tmp_path / "retired-original.sqlite"
    store = BackupBeforeCandidateStore(db, backup)
    _setup(db, store, task_count=2)
    runner = RecordingRunner(tmp_path / "ws-first", allowed_commands={_command()})

    with pytest.raises(SimulatedCrash):
        _application(store, runner).run_executable("e")
    # The backup B1 captured the baseline-settled state (candidate untouched).

    # The live database then progresses past the backup: full run, promotion.
    continued = RecordingRunner(
        tmp_path / "ws-continued", allowed_commands={_command()}
    )
    full = _application(store, continued).run_executable("e")
    assert full.gate_status == "PASS" and full.promoted
    assert store.load_deployment().generation == 2
    assert store.budget_snapshot("e")["settled_total"] == 400
    store.close()

    _assert_backup_is_consistent(backup)
    # Lose the progressed database; restore the *older* backup over it.
    _retire_and_restore(db, backup, retired)
    assert retired.exists() and db.exists()

    reopened = SqliteStore(db)
    # The restored state is exactly B1: generation 1, baseline settled only.
    assert reopened.load_deployment().generation == 1
    assert reopened.budget_snapshot("e")["settled_total"] == 200
    assert reopened.list_trials("e") == []

    resumed_runner = RecordingRunner(
        tmp_path / "ws-resumed", allowed_commands={_command()}
    )
    result = _application(reopened, resumed_runner).run_executable("e")
    # Resuming from the stale backup redoes no baseline work and no
    # settlement: the candidate runs once per task, rows and generation stay
    # consistent, and CAS promotion works on the restored database.
    assert result.gate_status == "PASS" and result.promoted
    assert resumed_runner.dispatches == [("candidate", "t1"), ("candidate", "t2")]
    trials = reopened.list_trials("e")
    assert len(trials) == 1 and trials[0]["status"] == "SUCCEEDED"
    after = reopened.budget_snapshot("e")
    assert after["settled_total"] == 400  # baseline 200 + candidate 200, once
    assert after["open_total"] == 0
    deployment = reopened.load_deployment()
    assert deployment.generation == 2
    assert deployment.active_hash == trials[0]["candidate_hash"]
    assert reopened.active() == trials[0]["candidate_hash"]
    reopened.close()


# --- row 14: Hypothesis operation-sequence invariants -------------------------

_HYPOTHESIS_LIMIT = 1_000


@given(data=st.data())
@settings(max_examples=60, deadline=None, database=None)
def test_hypothesis_budget_operation_sequences_preserve_invariants(data: Any) -> None:
    """Permuted reserve/settle/hold/release sequences on a temporary database.

    Every step is checked against explicit postconditions (balances,
    settled_total, open/unknown reservations, debt) and the contract either
    succeeds or raises the documented BudgetError - an unexpected result in
    either direction fails the test and Hypothesis shrinks to a minimal
    failing sequence.
    """

    plan = data.draw(
        st.lists(
            st.sampled_from(["reserve", "settle", "settle_unknown", "hold", "release"]),
            min_size=1,
            max_size=12,
        )
    )
    amounts = data.draw(
        st.lists(
            st.integers(min_value=1, max_value=_HYPOTHESIS_LIMIT),
            min_size=len(plan),
            max_size=len(plan),
        )
    )
    actuals = data.draw(
        st.lists(
            st.integers(min_value=0, max_value=2 * _HYPOTHESIS_LIMIT),
            min_size=len(plan),
            max_size=len(plan),
        )
    )

    with tempfile.TemporaryDirectory() as directory:
        store = SqliteStore(Path(directory) / "hypothesis.sqlite")
        _simple_experiment(store, limit=_HYPOTHESIS_LIMIT)
        open_amounts: dict[str, int] = {}
        settled_total = 0
        unknown: set[str] = set()
        settled_ids: set[str] = set()
        debt: dict[str, int] = {}

        def check_snapshot() -> None:
            snapshot = store.budget_snapshot("e")
            open_total = sum(open_amounts.values())
            assert settled_total + open_total <= _HYPOTHESIS_LIMIT  # capacity invariant
            assert snapshot["settled_total"] == settled_total
            assert snapshot["open_total"] == open_total
            assert sorted(snapshot["open_reservations"]) == sorted(open_amounts)
            assert sorted(snapshot["unknown_reservations"]) == sorted(unknown)
            assert snapshot["debt_total"] == sum(debt.values())
            assert snapshot["debts"] == debt

        for kind, amount, actual in zip(plan, amounts, actuals):
            target = next(iter(open_amounts), None)
            if kind == "reserve":
                if (
                    settled_total + sum(open_amounts.values()) + amount
                    <= _HYPOTHESIS_LIMIT
                ):
                    reservation_id = store.reserve("e", amount)
                    open_amounts[reservation_id] = amount
                else:
                    with pytest.raises(
                        BudgetError, match="reservation exceeds budget limit"
                    ):
                        store.reserve("e", amount)
            elif target is None:
                continue  # nothing to act on; the sequence stays valid
            elif kind == "settle":
                other_open = sum(open_amounts.values()) - open_amounts[target]
                if settled_total + actual + other_open <= _HYPOTHESIS_LIMIT:
                    store.settle(target, actual)
                    settled_total += actual
                    del open_amounts[target]
                    settled_ids.add(target)
                    unknown.discard(target)
                    debt.pop(target, None)  # a successful settlement clears the debt
                else:
                    with pytest.raises(
                        BudgetError, match="actual cost exceeds experiment budget limit"
                    ):
                        store.settle(target, actual)
                    # Rejected: the reservation stays held and the measured
                    # overage is recorded as debt without truncation.
                    if actual > open_amounts[target]:
                        debt[target] = actual - open_amounts[target]
            elif kind == "settle_unknown":
                store.settle(target, None)
                unknown.add(target)
            elif kind == "hold":
                store.hold_unknown(target)
                unknown.add(target)
            elif kind == "release":
                store.release_reservation(target)
                del open_amounts[target]
                unknown.discard(target)
                # The debt of a released reservation stays on the books: it
                # records an incurred cost, not an open reservation.
            check_snapshot()

        # Final postconditions: no reservation was settled twice and every
        # settled id is gone from the open list.
        snapshot = store.budget_snapshot("e")
        assert not settled_ids & set(snapshot["open_reservations"])
        assert snapshot["settled_total"] == settled_total
        store.close()
