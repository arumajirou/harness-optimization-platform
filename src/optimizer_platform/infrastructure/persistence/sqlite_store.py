"""SQLite persistence for deployments, trials, experiments, budgets, and promotion history."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from optimizer_platform.contracts.candidate import CandidateVersion, canonical_hash
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.events import Event
from optimizer_platform.contracts.execution import (
    CostBreakdown,
    ExecutionIntent,
    ExecutionRequest,
    ExecutionResult,
)
from optimizer_platform.contracts.reconciliation import (
    FEEDBACK_INTENT_STATES,
    TRIAL_BINDING_STATES,
    FeedbackIntent,
    TrialBinding,
)
from optimizer_platform.contracts.study import StudyBinding
from optimizer_platform.modules.experiments.domain import BudgetError, TrialError
from optimizer_platform.modules.registry.domain import (
    CandidateModified,
    Deployment,
    PromotionConflict,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS deployments (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    active_hash TEXT,
    previous_hash TEXT,
    generation INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS trials (
    trial_id TEXT PRIMARY KEY,
    experiment_id TEXT NOT NULL,
    candidate_hash TEXT NOT NULL,
    task_revision TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL,
    reserved_cost INTEGER NOT NULL,
    actual_cost INTEGER,
    reservation_id TEXT,
    environment_revision TEXT
);
CREATE TABLE IF NOT EXISTS experiments (
    experiment_id TEXT PRIMARY KEY,
    baseline_hash TEXT NOT NULL,
    candidate_hash TEXT NOT NULL,
    budget_limit INTEGER NOT NULL,
    quality_floor REAL NOT NULL,
    tolerance REAL NOT NULL,
    min_samples INTEGER NOT NULL,
    baseline_quality REAL NOT NULL,
    candidate_quality REAL NOT NULL,
    cost_known INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'CREATED'
);
CREATE TABLE IF NOT EXISTS candidates (
    content_hash TEXT PRIMARY KEY,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS budget_reservations (
    reservation_id TEXT PRIMARY KEY,
    experiment_id TEXT NOT NULL,
    amount_micro_usd INTEGER NOT NULL,
    settled INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS budget_settlements (
    experiment_id TEXT PRIMARY KEY,
    settled_total INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS promotions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    generation INTEGER NOT NULL,
    action TEXT NOT NULL,
    from_hash TEXT,
    to_hash TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS experiment_details (
    experiment_id TEXT PRIMARY KEY,
    details_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS trial_executions (
    idempotency_key TEXT PRIMARY KEY,
    experiment_id TEXT NOT NULL,
    result_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS execution_intents (
    idempotency_key TEXT PRIMARY KEY,
    experiment_id TEXT NOT NULL,
    trial_id TEXT NOT NULL,
    reservation_id TEXT NOT NULL,
    request_json TEXT NOT NULL,
    dispatch_state TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS evaluations (
    experiment_id TEXT NOT NULL,
    candidate_hash TEXT NOT NULL,
    report_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (experiment_id, candidate_hash)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL,
    experiment_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS candidate_lineage (
    content_hash TEXT PRIMARY KEY,
    parent_hash TEXT,
    optimizer_source TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS budget_reservation_details (
    reservation_id TEXT PRIMARY KEY,
    actual_cost INTEGER,
    unknown INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS budget_settlement_rows (
    reservation_id TEXT PRIMARY KEY,
    actual_cost INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS budget_debts (
    reservation_id TEXT PRIMARY KEY,
    experiment_id TEXT NOT NULL,
    debt_micro_usd INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS study_bindings (
    binding_id TEXT PRIMARY KEY,
    experiment_id TEXT NOT NULL,
    optimizer_id TEXT NOT NULL,
    storage_ref TEXT NOT NULL,
    study_name TEXT NOT NULL,
    search_digest TEXT NOT NULL,
    sdk_version TEXT,
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    UNIQUE (experiment_id, optimizer_id),
    UNIQUE (storage_ref, study_name)
);
CREATE TABLE IF NOT EXISTS trial_bindings (
    binding_id TEXT PRIMARY KEY,
    experiment_id TEXT NOT NULL,
    request_id TEXT UNIQUE,
    upstream_number INTEGER,
    proposal_hash TEXT,
    candidate_hash TEXT,
    trial_id TEXT,
    state TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    UNIQUE (experiment_id, upstream_number)
);
CREATE TABLE IF NOT EXISTS feedback_intents (
    intent_id TEXT PRIMARY KEY,
    binding_id TEXT NOT NULL UNIQUE,
    upstream_number INTEGER,
    report_id TEXT,
    outcome TEXT NOT NULL,
    value REAL,
    payload_digest TEXT,
    state TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS confirmation_evaluations (
    evaluation_id TEXT PRIMARY KEY,
    experiment_id TEXT NOT NULL,
    candidate_hash TEXT NOT NULL,
    upstream_number INTEGER,
    gate_status TEXT NOT NULL,
    report_id TEXT,
    created_at TEXT NOT NULL
);
"""


def _utcnow() -> str:
    return datetime.now(UTC).isoformat()


def _json_default(value: Any) -> Any:
    if isinstance(value, dict):
        return value
    if hasattr(value, "items"):
        return dict(value)
    if isinstance(value, (tuple, list)):
        return list(value)
    if hasattr(value, "__dataclass_fields__"):
        return {name: getattr(value, name) for name in value.__dataclass_fields__}
    if hasattr(value, "value"):
        return value.value
    raise TypeError(f"cannot serialize {type(value).__name__}")


def _dumps(value: Any) -> str:
    return json.dumps(value, default=_json_default, sort_keys=True, allow_nan=False)


def _cost_from_dict(value: Any) -> CostBreakdown | None:
    if value is None:
        return None
    return CostBreakdown(
        **{key: value.get(key) for key in CostBreakdown.__dataclass_fields__}
    )


def _report_from_dict(value: dict[str, Any]) -> EvaluationReport:
    data = dict(value)
    data["reasons"] = tuple(data.get("reasons", ()))
    for key in ("cost", "baseline_cost", "candidate_cost"):
        data[key] = _cost_from_dict(data.get(key))
    return EvaluationReport(**data)


def _result_from_dict(value: dict[str, Any]) -> ExecutionResult:
    data = dict(value)
    data["cost_breakdown"] = _cost_from_dict(
        data.get("cost_breakdown")
    ) or CostBreakdown.from_total(None)
    data["evidence_refs"] = tuple(data.get("evidence_refs", ()))
    return ExecutionResult(**data)


class SqliteStore:
    def __init__(self, path: str | Path) -> None:
        self._conn = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
        self._conn.execute("PRAGMA busy_timeout=30000")
        self._conn.executescript(_SCHEMA)
        # Keep existing development databases readable while adding the
        # durable execution-intent columns used by atomic reservation/trial.
        trial_columns = {
            row[1] for row in self._conn.execute("PRAGMA table_info(trials)").fetchall()
        }
        if "reservation_id" not in trial_columns:
            self._conn.execute("ALTER TABLE trials ADD COLUMN reservation_id TEXT")
        if "environment_revision" not in trial_columns:
            self._conn.execute(
                "ALTER TABLE trials ADD COLUMN environment_revision TEXT"
            )
        self._conn.commit()
        self._lock = threading.RLock()

    @contextmanager
    def _write(self) -> Iterator[None]:
        """Serialize writers across threads and SQLite connections."""

        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield
            except Exception:
                self._conn.rollback()
                raise
            else:
                self._conn.commit()

    # --- deployment (CAS) ---

    def load_deployment(self) -> Deployment:
        row = self._conn.execute(
            "SELECT active_hash, previous_hash, generation FROM deployments WHERE id = 1"
        ).fetchone()
        if row is None:
            return Deployment()
        return Deployment(active_hash=row[0], previous_hash=row[1], generation=row[2])

    def save_deployment(self, deployment: Deployment, expected_generation: int) -> None:
        with self._lock:
            current = self.load_deployment()
            if current.generation != expected_generation:
                raise PromotionConflict(
                    f"expected generation {expected_generation}, found {current.generation}"
                )
            self._conn.execute(
                "INSERT INTO deployments (id, active_hash, previous_hash, generation) VALUES (1, ?, ?, ?)"
                " ON CONFLICT(id) DO UPDATE SET active_hash=excluded.active_hash,"
                " previous_hash=excluded.previous_hash, generation=excluded.generation",
                (
                    deployment.active_hash,
                    deployment.previous_hash,
                    deployment.generation,
                ),
            )
            self._conn.commit()

    # --- trials ---

    def insert_trial(
        self,
        trial_id: str,
        experiment_id: str,
        candidate_hash: str,
        task_revision: str,
        attempt: int,
        idempotency_key: str,
        status: str,
        reserved_cost: int,
        reservation_id: str | None = None,
        environment_revision: str | None = None,
    ) -> None:
        with self._write():
            self._conn.execute(
                "INSERT INTO trials (trial_id, experiment_id, candidate_hash, task_revision, attempt,"
                " idempotency_key, status, reserved_cost, actual_cost, reservation_id, environment_revision)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)",
                (
                    trial_id,
                    experiment_id,
                    candidate_hash,
                    task_revision,
                    attempt,
                    idempotency_key,
                    status,
                    reserved_cost,
                    reservation_id,
                    environment_revision,
                ),
            )

    def finalize_trial(
        self, trial_id: str, status: str, actual_cost: int | None
    ) -> None:
        terminal = {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED"}
        allowed = terminal | {
            "PENDING",
            "RESERVED",
            "RUNNING",
            "EXECUTION_UNCERTAIN",
            "BILLING_UNCERTAIN",
        }
        if status not in allowed:
            raise TrialError(f"invalid trial status {status}")
        with self._write():
            row = self._conn.execute(
                "SELECT status FROM trials WHERE trial_id = ?", (trial_id,)
            ).fetchone()
            if row is None:
                raise TrialError(f"unknown trial {trial_id}")
            if row[0] in terminal:
                raise TrialError(f"trial {trial_id} already finalized as {row[0]}")
            self._conn.execute(
                "UPDATE trials SET status = ?, actual_cost = ? WHERE trial_id = ?",
                (status, actual_cost, trial_id),
            )

    def completed_idempotency_keys(self, experiment_id: str) -> set[str]:
        rows = self._conn.execute(
            "SELECT idempotency_key FROM trials WHERE experiment_id = ? AND status IN ('SUCCEEDED','FAILED','TIMED_OUT')",
            (experiment_id,),
        ).fetchall()
        return {r[0] for r in rows}

    def list_trials(self, experiment_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT trial_id, candidate_hash, task_revision, attempt, idempotency_key, status, reserved_cost, actual_cost,"
            " reservation_id, environment_revision FROM trials WHERE experiment_id = ? ORDER BY rowid",
            (experiment_id,),
        ).fetchall()
        return [
            {
                "trial_id": r[0],
                "candidate_hash": r[1],
                "task_revision": r[2],
                "attempt": r[3],
                "idempotency_key": r[4],
                "status": r[5],
                "reserved_cost": r[6],
                "actual_cost": r[7],
                "reservation_id": r[8],
                "environment_revision": r[9],
            }
            for r in rows
        ]

    # --- experiments ---

    def create_experiment(
        self,
        experiment_id: str,
        baseline: dict[str, Any],
        candidate: dict[str, Any],
        budget_limit: int,
        quality_floor: float,
        tolerance: float,
        min_samples: int,
        baseline_quality: float,
        candidate_quality: float,
        cost_known: bool = True,
        details: dict[str, Any] | None = None,
    ) -> None:
        baseline_hash = canonical_hash_of(baseline)
        candidate_hash = canonical_hash_of(candidate)
        with self._lock:
            self._conn.execute(
                "INSERT INTO experiments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    experiment_id,
                    baseline_hash,
                    candidate_hash,
                    budget_limit,
                    quality_floor,
                    tolerance,
                    min_samples,
                    baseline_quality,
                    candidate_quality,
                    int(cost_known),
                    "CREATED",
                ),
            )
            self._persist_candidate(baseline_hash, baseline)
            self._persist_candidate(candidate_hash, candidate)
            detail_values = dict(details or {})
            detail_values.setdefault("baseline_config", baseline)
            detail_values.setdefault("candidate_config", candidate)
            self._conn.execute(
                "INSERT INTO experiment_details VALUES (?, ?)"
                " ON CONFLICT(experiment_id) DO UPDATE SET details_json = excluded.details_json",
                (experiment_id, _dumps(detail_values)),
            )
            self._conn.commit()

    def _persist_candidate(self, content_hash: str, payload: dict[str, Any]) -> None:
        self._conn.execute(
            "INSERT INTO candidates VALUES (?, ?, ?) ON CONFLICT(content_hash) DO NOTHING",
            (content_hash, json.dumps(payload, sort_keys=True), _utcnow()),
        )

    def get_experiment(self, experiment_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT experiment_id, baseline_hash, candidate_hash, budget_limit, quality_floor,"
            " tolerance, min_samples, baseline_quality, candidate_quality, cost_known, status"
            " FROM experiments WHERE experiment_id = ?",
            (experiment_id,),
        ).fetchone()
        if row is None:
            return None
        result = {
            "experiment_id": row[0],
            "baseline_hash": row[1],
            "candidate_hash": row[2],
            "budget_limit": row[3],
            "quality_floor": row[4],
            "tolerance": row[5],
            "min_samples": row[6],
            "baseline_quality": row[7],
            "candidate_quality": row[8],
            "cost_known": bool(row[9]),
            "status": row[10],
        }
        detail_row = self._conn.execute(
            "SELECT details_json FROM experiment_details WHERE experiment_id = ?",
            (experiment_id,),
        ).fetchone()
        if detail_row:
            result.update(json.loads(detail_row[0]))
        return result

    def update_experiment_details(
        self, experiment_id: str, details: dict[str, Any]
    ) -> None:
        """Merge executable/runtime metadata without discarding existing fields."""

        with self._write():
            row = self._conn.execute(
                "SELECT details_json FROM experiment_details WHERE experiment_id = ?",
                (experiment_id,),
            ).fetchone()
            if row is None:
                exists = self._conn.execute(
                    "SELECT 1 FROM experiments WHERE experiment_id = ?",
                    (experiment_id,),
                ).fetchone()
                if exists is None:
                    raise KeyError(f"unknown experiment {experiment_id}")
                current: dict[str, Any] = {}
            else:
                current = json.loads(row[0])
            current.update(dict(details))
            self._conn.execute(
                "INSERT INTO experiment_details (experiment_id, details_json) VALUES (?, ?)"
                " ON CONFLICT(experiment_id) DO UPDATE SET details_json = excluded.details_json",
                (experiment_id, _dumps(current)),
            )

    # --- study bindings (search resume) ---

    _BINDING_SELECT = (
        "SELECT binding_id, experiment_id, optimizer_id, storage_ref, study_name,"
        " search_digest, sdk_version, revision, created_at FROM study_bindings"
    )

    @staticmethod
    def _binding_from_row(row: tuple[Any, ...]) -> StudyBinding:
        return StudyBinding(
            binding_id=row[0],
            experiment_id=row[1],
            optimizer_id=row[2],
            storage_ref=row[3],
            study_name=row[4],
            search_digest=row[5],
            sdk_version=row[6],
            revision=row[7],
            created_at=row[8],
        )

    def get_study_binding(
        self, experiment_id: str, optimizer_id: str
    ) -> StudyBinding | None:
        row = self._conn.execute(
            self._BINDING_SELECT + " WHERE experiment_id = ? AND optimizer_id = ?",
            (experiment_id, optimizer_id),
        ).fetchone()
        return self._binding_from_row(row) if row is not None else None

    def bind_study(
        self,
        experiment_id: str,
        optimizer_id: str,
        storage_ref: str,
        study_name: str,
        search_digest: str,
        sdk_version: str | None = None,
    ) -> StudyBinding:
        """Record the experiment-to-study correspondence.

        Concurrent initializers converge on the winning row: the insert is
        ignored on conflict and the stored binding is returned.  A collision
        on the storage/name pair from a different experiment is an error.
        """

        binding_id = uuid.uuid4().hex
        created_at = _utcnow()
        with self._write():
            self._conn.execute(
                "INSERT OR IGNORE INTO study_bindings"
                " (binding_id, experiment_id, optimizer_id, storage_ref, study_name,"
                "  search_digest, sdk_version, revision, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)",
                (
                    binding_id,
                    experiment_id,
                    optimizer_id,
                    storage_ref,
                    study_name,
                    search_digest,
                    sdk_version,
                    created_at,
                ),
            )
            row = self._conn.execute(
                self._BINDING_SELECT + " WHERE experiment_id = ? AND optimizer_id = ?",
                (experiment_id, optimizer_id),
            ).fetchone()
            if row is None:
                raise ValueError(
                    f"study binding conflict for {study_name!r} at {storage_ref!r}"
                )
        return self._binding_from_row(row)

    # --- reconciliation records (F02) ---

    @staticmethod
    def _trial_binding_from_row(row: tuple[Any, ...]) -> TrialBinding:
        return TrialBinding(
            binding_id=row[0],
            experiment_id=row[1],
            request_id=row[2],
            upstream_number=row[3],
            proposal_hash=row[4],
            candidate_hash=row[5],
            trial_id=row[6],
            state=row[7],
            revision=row[8],
            created_at=row[9],
        )

    _TRIAL_BINDING_COLUMNS = (
        "binding_id, experiment_id, request_id, upstream_number, proposal_hash,"
        " candidate_hash, trial_id, state, revision, created_at"
    )

    def _trial_binding_select(self) -> str:
        return f"SELECT {self._TRIAL_BINDING_COLUMNS} FROM trial_bindings"

    _INTENT_COLUMNS = (
        "intent_id, binding_id, upstream_number, report_id, outcome, value,"
        " payload_digest, state, revision, created_at"
    )

    @staticmethod
    def _intent_from_row(row: tuple[Any, ...]) -> FeedbackIntent:
        return FeedbackIntent(
            intent_id=row[0],
            binding_id=row[1],
            upstream_number=row[2],
            report_id=row[3],
            outcome=row[4],
            value=row[5],
            payload_digest=row[6],
            state=row[7],
            revision=row[8],
            created_at=row[9],
        )

    def record_trial_binding(
        self,
        *,
        experiment_id: str,
        request_id: str | None = None,
        upstream_number: int | None = None,
        proposal_hash: str | None = None,
        candidate_hash: str | None = None,
        trial_id: str | None = None,
        state: str,
    ) -> TrialBinding:
        """Record one local-trial-to-upstream-trial correspondence.

        The upstream number becomes unique once assigned (UNIQUE per
        experiment); an unassigned number is NULL and may repeat.
        """

        if state not in TRIAL_BINDING_STATES:
            raise ValueError(f"invalid trial binding state {state}")
        binding_id = uuid.uuid4().hex
        created_at = _utcnow()
        with self._write():
            self._conn.execute(
                "INSERT INTO trial_bindings"
                f" ({self._TRIAL_BINDING_COLUMNS})"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)",
                (
                    binding_id,
                    experiment_id,
                    request_id,
                    upstream_number,
                    proposal_hash,
                    candidate_hash,
                    trial_id,
                    state,
                    created_at,
                ),
            )
            row = self._conn.execute(
                self._trial_binding_select() + " WHERE binding_id = ?", (binding_id,)
            ).fetchone()
        return self._trial_binding_from_row(row)

    def list_trial_bindings(self, experiment_id: str) -> list[TrialBinding]:
        rows = self._conn.execute(
            self._trial_binding_select() + " WHERE experiment_id = ? ORDER BY rowid",
            (experiment_id,),
        ).fetchall()
        return [self._trial_binding_from_row(row) for row in rows]

    def update_trial_binding(
        self,
        binding_id: str,
        *,
        expected_revision: int,
        request_id: str | None = None,
        candidate_hash: str | None = None,
        trial_id: str | None = None,
        state: str | None = None,
    ) -> TrialBinding | None:
        """Apply a state change under expected-revision conflict detection.

        Returns None when a concurrent writer already moved the revision; the
        loser must re-read instead of overwriting.
        """

        if state is not None and state not in TRIAL_BINDING_STATES:
            raise ValueError(f"invalid trial binding state {state}")
        with self._write():
            row = self._conn.execute(
                self._trial_binding_select() + " WHERE binding_id = ? AND revision = ?",
                (binding_id, expected_revision),
            ).fetchone()
            if row is None:
                return None
            assignments = ["revision = ?"]
            values: list[Any] = [expected_revision + 1]
            for column, value in (
                ("request_id", request_id),
                ("candidate_hash", candidate_hash),
                ("trial_id", trial_id),
                ("state", state),
            ):
                if value is not None:
                    assignments.append(f"{column} = ?")
                    values.append(value)
            values.append(binding_id)
            self._conn.execute(
                f"UPDATE trial_bindings SET {', '.join(assignments)} WHERE binding_id = ?",
                values,
            )
            updated = self._conn.execute(
                self._trial_binding_select() + " WHERE binding_id = ?", (binding_id,)
            ).fetchone()
        return self._trial_binding_from_row(updated)

    def record_feedback_intent(
        self,
        *,
        binding_id: str,
        upstream_number: int | None,
        report_id: str | None,
        outcome: str,
        value: float | None,
        payload_digest: str | None,
        state: str,
    ) -> FeedbackIntent:
        """Save the planned terminal notification before it is sent.

        One trial gets exactly one intent (UNIQUE binding_id); a repeated
        call converges on the stored row instead of duplicating the notice.
        A valueless failure (value None) stays apart from the numeric 0.0.
        """

        if state not in FEEDBACK_INTENT_STATES:
            raise ValueError(f"invalid feedback intent state {state}")
        intent_id = uuid.uuid4().hex
        created_at = _utcnow()
        with self._write():
            self._conn.execute(
                "INSERT OR IGNORE INTO feedback_intents"
                f" ({self._INTENT_COLUMNS})"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)",
                (
                    intent_id,
                    binding_id,
                    upstream_number,
                    report_id,
                    outcome,
                    value,
                    payload_digest,
                    state,
                    created_at,
                ),
            )
            row = self._conn.execute(
                f"SELECT {self._INTENT_COLUMNS} FROM feedback_intents WHERE binding_id = ?",
                (binding_id,),
            ).fetchone()
        return self._intent_from_row(row)

    def get_feedback_intent(self, binding_id: str) -> FeedbackIntent | None:
        row = self._conn.execute(
            f"SELECT {self._INTENT_COLUMNS} FROM feedback_intents WHERE binding_id = ?",
            (binding_id,),
        ).fetchone()
        return self._intent_from_row(row) if row is not None else None

    def set_feedback_intent_state(
        self, intent_id: str, state: str, expected_revision: int
    ) -> FeedbackIntent | None:
        if state not in FEEDBACK_INTENT_STATES:
            raise ValueError(f"invalid feedback intent state {state}")
        with self._write():
            row = self._conn.execute(
                f"SELECT {self._INTENT_COLUMNS} FROM feedback_intents"
                " WHERE intent_id = ? AND revision = ?",
                (intent_id, expected_revision),
            ).fetchone()
            if row is None:
                return None
            self._conn.execute(
                "UPDATE feedback_intents SET state = ?, revision = ? WHERE intent_id = ?",
                (state, expected_revision + 1, intent_id),
            )
            updated = self._conn.execute(
                f"SELECT {self._INTENT_COLUMNS} FROM feedback_intents WHERE intent_id = ?",
                (intent_id,),
            ).fetchone()
        return self._intent_from_row(updated)

    def record_confirmation_evaluation(
        self,
        *,
        experiment_id: str,
        candidate_hash: str,
        upstream_number: int | None,
        gate_status: str,
        report_id: str | None,
    ) -> str:
        """Record one independent confirmation check under a fresh evaluation ID."""

        evaluation_id = uuid.uuid4().hex
        with self._write():
            self._conn.execute(
                "INSERT INTO confirmation_evaluations"
                " (evaluation_id, experiment_id, candidate_hash, upstream_number,"
                "  gate_status, report_id, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    evaluation_id,
                    experiment_id,
                    candidate_hash,
                    upstream_number,
                    gate_status,
                    report_id,
                    _utcnow(),
                ),
            )
        return evaluation_id

    def list_confirmation_evaluations(self, experiment_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT evaluation_id, experiment_id, candidate_hash, upstream_number,"
            " gate_status, report_id, created_at FROM confirmation_evaluations"
            " WHERE experiment_id = ? ORDER BY rowid",
            (experiment_id,),
        ).fetchall()
        return [
            {
                "evaluation_id": r[0],
                "experiment_id": r[1],
                "candidate_hash": r[2],
                "upstream_number": r[3],
                "gate_status": r[4],
                "report_id": r[5],
                "created_at": r[6],
            }
            for r in rows
        ]

    def get_candidate(self, content_hash: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT content_hash, payload, created_at FROM candidates WHERE content_hash = ?",
            (content_hash,),
        ).fetchone()
        if row is None:
            return None
        return {
            "content_hash": row[0],
            "payload": json.loads(row[1]),
            "created_at": row[2],
        }

    # --- legacy budget implementation (superseded below) ---

    def _legacy_add_reservation(self, experiment_id: str, amount_micro_usd: int) -> str:
        if amount_micro_usd <= 0:
            raise BudgetError("reservation must be positive")
        with self._lock:
            limit = self._conn.execute(
                "SELECT budget_limit FROM experiments WHERE experiment_id = ?",
                (experiment_id,),
            ).fetchone()[0]
            open_total = self._conn.execute(
                "SELECT COALESCE(SUM(amount_micro_usd), 0) FROM budget_reservations"
                " WHERE experiment_id = ? AND settled = 0",
                (experiment_id,),
            ).fetchone()[0]
            settled_total = self._conn.execute(
                "SELECT COALESCE((SELECT settled_total FROM budget_settlements WHERE experiment_id = ?), 0)",
                (experiment_id,),
            ).fetchone()[0]
            if open_total + settled_total + amount_micro_usd > limit:
                raise BudgetError("reservation exceeds budget limit")
            reservation_id = uuid.uuid4().hex
            self._conn.execute(
                "INSERT INTO budget_reservations VALUES (?, ?, ?, 0)",
                (reservation_id, experiment_id, amount_micro_usd),
            )
            self._conn.commit()
            return reservation_id

    def _legacy_settle_reservation(
        self, experiment_id: str, reservation_id: str, actual_micro_usd: int
    ) -> None:
        if actual_micro_usd < 0:
            raise BudgetError("actual cost must be non-negative")
        with self._lock:
            cur = self._conn.execute(
                "UPDATE budget_reservations SET settled = 1"
                " WHERE reservation_id = ? AND experiment_id = ? AND settled = 0",
                (reservation_id, experiment_id),
            )
            if cur.rowcount == 0:
                raise BudgetError("unknown or already-settled reservation")
            self._conn.execute(
                "INSERT INTO budget_settlements (experiment_id, settled_total) VALUES (?, ?)"
                " ON CONFLICT(experiment_id) DO UPDATE SET settled_total = settled_total + excluded.settled_total",
                (experiment_id, actual_micro_usd),
            )
            self._conn.commit()

    def budget_snapshot(self, experiment_id: str) -> dict[str, Any]:
        settled = self._conn.execute(
            "SELECT COALESCE((SELECT settled_total FROM budget_settlements WHERE experiment_id = ?), 0)",
            (experiment_id,),
        ).fetchone()[0]
        open_rows = self._conn.execute(
            "SELECT reservation_id, amount_micro_usd FROM budget_reservations"
            " WHERE experiment_id = ? AND settled = 0",
            (experiment_id,),
        ).fetchall()
        open_total = sum(r[1] for r in open_rows)
        unknown_rows = self._conn.execute(
            "SELECT reservation_id FROM budget_reservation_details WHERE unknown = 1"
        ).fetchall()
        unknown_ids = {r[0] for r in unknown_rows}
        settled_rows = self._conn.execute(
            "SELECT reservation_id FROM budget_reservations WHERE experiment_id = ? AND settled = 1",
            (experiment_id,),
        ).fetchall()
        debt_rows = self._conn.execute(
            "SELECT reservation_id, debt_micro_usd FROM budget_debts WHERE experiment_id = ?"
            " ORDER BY reservation_id",
            (experiment_id,),
        ).fetchall()
        return {
            "settled_total": settled,
            "open_total": open_total,
            "open_reservations": [r[0] for r in open_rows],
            "settled_reservations": [r[0] for r in settled_rows],
            "unknown_reservations": [r[0] for r in open_rows if r[0] in unknown_ids],
            "debt_total": sum(r[1] for r in debt_rows),
            "debts": {r[0]: r[1] for r in debt_rows},
        }

    # --- budget port (atomic across connections) ---

    def _reserve_in_transaction(self, experiment_id: str, amount_micro_usd: int) -> str:
        """Insert a reservation using the caller's open transaction."""

        row = self._conn.execute(
            "SELECT budget_limit FROM experiments WHERE experiment_id = ?",
            (experiment_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f"unknown experiment {experiment_id}")
        open_total = self._conn.execute(
            "SELECT COALESCE(SUM(amount_micro_usd), 0) FROM budget_reservations"
            " WHERE experiment_id = ? AND settled = 0",
            (experiment_id,),
        ).fetchone()[0]
        settled = self._conn.execute(
            "SELECT COALESCE(settled_total, 0) FROM budget_settlements WHERE experiment_id = ?",
            (experiment_id,),
        ).fetchone()
        settled_total = settled[0] if settled else 0
        if open_total + settled_total + amount_micro_usd > row[0]:
            raise BudgetError("reservation exceeds budget limit")
        reservation_id = uuid.uuid4().hex
        self._conn.execute(
            "INSERT INTO budget_reservations VALUES (?, ?, ?, 0)",
            (reservation_id, experiment_id, amount_micro_usd),
        )
        self._conn.execute(
            "INSERT INTO budget_reservation_details VALUES (?, NULL, 0)",
            (reservation_id,),
        )
        return reservation_id

    def reserve(self, experiment_id: str, amount_micro_usd: int) -> str:
        if (
            isinstance(amount_micro_usd, bool)
            or not isinstance(amount_micro_usd, int)
            or amount_micro_usd <= 0
        ):
            raise BudgetError("reservation must be a positive integer")
        with self._write():
            return self._reserve_in_transaction(experiment_id, amount_micro_usd)

    def reserve_trial(
        self,
        *,
        experiment_id: str,
        amount_micro_usd: int,
        trial_id: str,
        candidate_hash: str,
        task_revision: str,
        environment_revision: str,
        attempt: int,
        idempotency_key: str,
        status: str = "RUNNING",
        request: ExecutionRequest | None = None,
    ) -> str:
        """Atomically reserve budget and persist the durable execution intent."""

        if (
            isinstance(amount_micro_usd, bool)
            or not isinstance(amount_micro_usd, int)
            or amount_micro_usd <= 0
        ):
            raise BudgetError("reservation must be a positive integer")
        if request is not None and (
            request.idempotency_key != idempotency_key
            or request.config_hash != candidate_hash
            or request.task_revision != task_revision
            or request.environment_revision != environment_revision
            or request.attempt != attempt
        ):
            raise ValueError("execution request does not match trial identity")
        with self._write():
            reservation_id = self._reserve_in_transaction(
                experiment_id, amount_micro_usd
            )
            if request is not None:
                request = replace(request, reservation_id=reservation_id)
                self._conn.execute(
                    "INSERT INTO execution_intents VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        idempotency_key,
                        experiment_id,
                        trial_id,
                        reservation_id,
                        _dumps(request),
                        "PENDING",
                        _utcnow(),
                    ),
                )
            self._conn.execute(
                "INSERT INTO trials (trial_id, experiment_id, candidate_hash, task_revision, attempt,"
                " idempotency_key, status, reserved_cost, actual_cost, reservation_id, environment_revision)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)",
                (
                    trial_id,
                    experiment_id,
                    candidate_hash,
                    task_revision,
                    attempt,
                    idempotency_key,
                    status,
                    amount_micro_usd,
                    reservation_id,
                    environment_revision,
                ),
            )
            return reservation_id

    def record_start_failure(self, trial_id: str) -> None:
        """Atomically mark a never-started trial and release its reservation."""

        with self._write():
            row = self._conn.execute(
                "SELECT reservation_id FROM trials WHERE trial_id = ? AND status = 'RUNNING'",
                (trial_id,),
            ).fetchone()
            if row is None or row[0] is None:
                raise TrialError(f"trial {trial_id} is not running with a reservation")
            released = self._conn.execute(
                "DELETE FROM budget_reservations WHERE reservation_id = ? AND settled = 0",
                (row[0],),
            )
            if released.rowcount == 0:
                raise BudgetError("unknown or already-settled reservation")
            self._conn.execute(
                "DELETE FROM budget_reservation_details WHERE reservation_id = ?",
                (row[0],),
            )
            self._conn.execute(
                "UPDATE trials SET status = 'START_FAILED', reservation_id = NULL WHERE trial_id = ?",
                (trial_id,),
            )
            self._conn.execute(
                "UPDATE execution_intents SET dispatch_state = 'START_FAILED' WHERE trial_id = ?",
                (trial_id,),
            )

    def restart_trial(self, trial_id: str, amount_micro_usd: int) -> str:
        """Atomically reserve budget again for a trial whose start failed."""

        if (
            isinstance(amount_micro_usd, bool)
            or not isinstance(amount_micro_usd, int)
            or amount_micro_usd <= 0
        ):
            raise BudgetError("reservation must be a positive integer")
        with self._write():
            row = self._conn.execute(
                "SELECT experiment_id FROM trials WHERE trial_id = ? AND status = 'START_FAILED'",
                (trial_id,),
            ).fetchone()
            if row is None:
                raise TrialError(f"trial {trial_id} is not waiting for a restart")
            reservation_id = self._reserve_in_transaction(row[0], amount_micro_usd)
            self._conn.execute(
                "UPDATE trials SET status = 'RUNNING', reservation_id = ?, reserved_cost = ? WHERE trial_id = ?",
                (reservation_id, amount_micro_usd, trial_id),
            )
            intent_row = self._conn.execute(
                "SELECT idempotency_key, request_json FROM execution_intents WHERE trial_id = ?",
                (trial_id,),
            ).fetchone()
            if intent_row is not None:
                request = replace(
                    ExecutionRequest(**json.loads(intent_row[1])),
                    reservation_id=reservation_id,
                )
                self._conn.execute(
                    "UPDATE execution_intents SET reservation_id = ?, request_json = ?, dispatch_state = 'PENDING'"
                    " WHERE idempotency_key = ?",
                    (reservation_id, _dumps(request), intent_row[0]),
                )
            return reservation_id

    def add_reservation(self, experiment_id: str, amount_micro_usd: int) -> str:
        return self.reserve(experiment_id, amount_micro_usd)

    def settle(
        self,
        reservation_id: str,
        actual_micro_usd: int | None,
        experiment_id: str | None = None,
    ) -> None:
        if actual_micro_usd is not None and (
            isinstance(actual_micro_usd, bool)
            or not isinstance(actual_micro_usd, int)
            or actual_micro_usd < 0
        ):
            raise BudgetError("actual cost must be a non-negative integer or unknown")
        with self._write():
            row = self._conn.execute(
                "SELECT r.experiment_id, r.amount_micro_usd, r.settled, e.budget_limit"
                " FROM budget_reservations r JOIN experiments e ON e.experiment_id = r.experiment_id"
                " WHERE r.reservation_id = ?",
                (reservation_id,),
            ).fetchone()
            if row is None or (experiment_id is not None and row[0] != experiment_id):
                raise BudgetError("unknown reservation")
            if row[2]:
                raise BudgetError("unknown or already-settled reservation")
            if actual_micro_usd is None:
                self._conn.execute(
                    "INSERT INTO budget_reservation_details VALUES (?, NULL, 1)"
                    " ON CONFLICT(reservation_id) DO UPDATE SET unknown = 1",
                    (reservation_id,),
                )
                return
            other_open = self._conn.execute(
                "SELECT COALESCE(SUM(amount_micro_usd), 0) FROM budget_reservations"
                " WHERE experiment_id = ? AND settled = 0 AND reservation_id != ?",
                (row[0], reservation_id),
            ).fetchone()[0]
            settled_row = self._conn.execute(
                "SELECT COALESCE(settled_total, 0) FROM budget_settlements WHERE experiment_id = ?",
                (row[0],),
            ).fetchone()
            settled_total = settled_row[0] if settled_row else 0
            over_limit_rejected = False
            if settled_total + actual_micro_usd + other_open > row[3]:
                # Record the measured overage as debt without truncation: the
                # held reservation keeps covering ``row[1]`` and the unpayable
                # excess stays on the books, which keeps new reservations
                # suppressed while the debt is open.  The debt record is
                # committed together with this transaction; only the
                # settlement itself is rejected (raised after the commit).
                if actual_micro_usd > row[1]:
                    self._conn.execute(
                        "INSERT INTO budget_debts"
                        " (reservation_id, experiment_id, debt_micro_usd, created_at)"
                        " VALUES (?, ?, ?, ?)"
                        " ON CONFLICT(reservation_id) DO UPDATE SET"
                        " debt_micro_usd = excluded.debt_micro_usd, created_at = excluded.created_at",
                        (reservation_id, row[0], actual_micro_usd - row[1], _utcnow()),
                    )
                over_limit_rejected = True
            if not over_limit_rejected:
                self._conn.execute(
                    "UPDATE budget_reservations SET settled = 1 WHERE reservation_id = ?",
                    (reservation_id,),
                )
                self._conn.execute(
                    "DELETE FROM budget_debts WHERE reservation_id = ?",
                    (reservation_id,),
                )
                self._conn.execute(
                    "INSERT INTO budget_reservation_details VALUES (?, ?, 0)"
                    " ON CONFLICT(reservation_id) DO UPDATE SET actual_cost = excluded.actual_cost, unknown = 0",
                    (reservation_id, actual_micro_usd),
                )
                self._conn.execute(
                    "INSERT INTO budget_settlement_rows VALUES (?, ?, ?)",
                    (reservation_id, actual_micro_usd, _utcnow()),
                )
                self._conn.execute(
                    "INSERT INTO budget_settlements (experiment_id, settled_total) VALUES (?, ?)"
                    " ON CONFLICT(experiment_id) DO UPDATE SET settled_total = settled_total + excluded.settled_total",
                    (row[0], actual_micro_usd),
                )
        if over_limit_rejected:
            raise BudgetError("actual cost exceeds experiment budget limit")

    def settle_reservation(
        self, experiment_id: str, reservation_id: str, actual_micro_usd: int | None
    ) -> None:
        self.settle(reservation_id, actual_micro_usd, experiment_id)

    def hold_unknown(
        self, reservation_id: str, reason: str = "unknown_billing"
    ) -> None:
        with self._write():
            cur = self._conn.execute(
                "UPDATE budget_reservation_details SET unknown = 1"
                " WHERE reservation_id = ? AND NOT EXISTS ("
                " SELECT 1 FROM budget_reservations WHERE reservation_id = ? AND settled = 1)",
                (reservation_id, reservation_id),
            )
            if cur.rowcount == 0:
                raise BudgetError("unknown or already-settled reservation")

    def snapshot(self, experiment_id: str) -> dict[str, Any]:
        return self.budget_snapshot(experiment_id)

    # --- candidate registry, evidence, and events ---

    def register(self, version: CandidateVersion) -> str:
        assert version.content_hash is not None
        with self._write():
            self._conn.execute(
                "INSERT INTO candidates VALUES (?, ?, ?) ON CONFLICT(content_hash) DO NOTHING",
                (version.content_hash, _dumps(version.to_payload()), _utcnow()),
            )
            self._conn.execute(
                "INSERT INTO candidate_lineage VALUES (?, ?, ?)"
                " ON CONFLICT(content_hash) DO NOTHING",
                (version.content_hash, version.parent_hash, version.optimizer_source),
            )
            return version.content_hash

    def get_candidate_version(self, content_hash: str) -> CandidateVersion | None:
        row = self._conn.execute(
            "SELECT c.payload, l.parent_hash, l.optimizer_source FROM candidates c"
            " LEFT JOIN candidate_lineage l ON l.content_hash = c.content_hash"
            " WHERE c.content_hash = ?",
            (content_hash,),
        ).fetchone()
        if row is None:
            return None
        return CandidateVersion(
            content_hash=content_hash,
            parent_hash=row[1],
            optimizer_source=row[2] or "unknown",
            config=json.loads(row[0]),
        )

    def get(self, content_hash: str) -> CandidateVersion | None:
        return self.get_candidate_version(content_hash)

    def active(self) -> str | None:
        return self.load_deployment().active_hash

    def promote(
        self, candidate_hash: str, evaluated_hash: str, expected_generation: int
    ) -> Deployment:
        with self._write():
            row = self._conn.execute(
                "SELECT payload FROM candidates WHERE content_hash = ?",
                (candidate_hash,),
            ).fetchone()
            if row is None:
                raise KeyError(f"unknown candidate {candidate_hash}")
            if canonical_hash(json.loads(row[0])) != candidate_hash:
                raise CandidateModified("stored candidate payload hash mismatch")
            current = self.load_deployment()
            updated = Deployment(
                current.active_hash, current.previous_hash, current.generation
            )
            updated.promote(candidate_hash, evaluated_hash, expected_generation)
            evaluation_rows = self._conn.execute(
                "SELECT report_json FROM evaluations WHERE candidate_hash = ?",
                (candidate_hash,),
            ).fetchall()
            has_passing_evaluation = any(
                (report := _report_from_dict(json.loads(row[0]))).gate_status == "PASS"
                and report.candidate_hash == candidate_hash
                and bool(report.evidence_id)
                and bool(report.task_revision)
                and bool(report.environment_revision)
                for row in evaluation_rows
            )
            baseline_bootstrap = False
            if current.active_hash is None and current.generation == 0:
                baseline_bootstrap = (
                    self._conn.execute(
                        "SELECT 1 FROM experiments WHERE baseline_hash = ?",
                        (candidate_hash,),
                    ).fetchone()
                    is not None
                )
            if not has_passing_evaluation and not baseline_bootstrap:
                raise ValueError("candidate has no passing evaluation")
            self._conn.execute(
                "INSERT INTO deployments (id, active_hash, previous_hash, generation) VALUES (1, ?, ?, ?)"
                " ON CONFLICT(id) DO UPDATE SET active_hash=excluded.active_hash,"
                " previous_hash=excluded.previous_hash, generation=excluded.generation",
                (updated.active_hash, updated.previous_hash, updated.generation),
            )
            self._conn.execute(
                "INSERT INTO promotions (generation, action, from_hash, to_hash, created_at) VALUES (?, ?, ?, ?, ?)",
                (
                    updated.generation,
                    "promote",
                    current.active_hash,
                    updated.active_hash,
                    _utcnow(),
                ),
            )
            return updated

    def rollback(self, expected_generation: int | None = None) -> Deployment:
        with self._write():
            current = self.load_deployment()
            updated = Deployment(
                current.active_hash, current.previous_hash, current.generation
            )
            updated.rollback(expected_generation)
            self._conn.execute(
                "INSERT INTO deployments (id, active_hash, previous_hash, generation) VALUES (1, ?, ?, ?)"
                " ON CONFLICT(id) DO UPDATE SET active_hash=excluded.active_hash,"
                " previous_hash=excluded.previous_hash, generation=excluded.generation",
                (updated.active_hash, updated.previous_hash, updated.generation),
            )
            self._conn.execute(
                "INSERT INTO promotions (generation, action, from_hash, to_hash, created_at) VALUES (?, ?, ?, ?, ?)",
                (
                    updated.generation,
                    "rollback",
                    current.active_hash,
                    updated.active_hash,
                    _utcnow(),
                ),
            )
            return updated

    def save_evaluation(
        self, experiment_id: str, candidate_hash: str, report: EvaluationReport
    ) -> None:
        if report.candidate_hash not in (None, candidate_hash):
            raise ValueError("evaluation candidate hash mismatch")
        if report.gate_status == "PASS" and report.candidate_hash != candidate_hash:
            raise ValueError("PASS evaluation requires the exact candidate identity")
        with self._write():
            self._conn.execute(
                "INSERT INTO evaluations VALUES (?, ?, ?, ?)"
                " ON CONFLICT(experiment_id, candidate_hash) DO UPDATE SET report_json = excluded.report_json",
                (experiment_id, candidate_hash, _dumps(report), _utcnow()),
            )

    def get_evaluation(
        self, experiment_id: str, candidate_hash: str
    ) -> EvaluationReport | None:
        row = self._conn.execute(
            "SELECT report_json FROM evaluations WHERE experiment_id = ? AND candidate_hash = ?",
            (experiment_id, candidate_hash),
        ).fetchone()
        return _report_from_dict(json.loads(row[0])) if row else None

    def save_execution(self, experiment_id: str, result: ExecutionResult) -> None:
        with self._write():
            self._conn.execute(
                "INSERT INTO trial_executions VALUES (?, ?, ?)"
                " ON CONFLICT(idempotency_key) DO UPDATE SET result_json = excluded.result_json",
                (result.idempotency_key, experiment_id, _dumps(result)),
            )
            intent_state = (
                "COMPLETED"
                if result.is_terminal() and not result.requires_reconciliation
                else "UNCERTAIN"
            )
            self._conn.execute(
                "UPDATE execution_intents SET dispatch_state = ? WHERE idempotency_key = ?",
                (intent_state, result.idempotency_key),
            )

    def get_execution(self, idempotency_key: str) -> ExecutionResult | None:
        row = self._conn.execute(
            "SELECT result_json FROM trial_executions WHERE idempotency_key = ?",
            (idempotency_key,),
        ).fetchone()
        return _result_from_dict(json.loads(row[0])) if row else None

    def save_execution_intent(
        self,
        *,
        experiment_id: str,
        trial_id: str,
        reservation_id: str,
        request: ExecutionRequest,
    ) -> None:
        if request.reservation_id != reservation_id:
            raise ValueError("execution intent reservation mismatch")
        with self._write():
            self._conn.execute(
                "INSERT INTO execution_intents VALUES (?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(idempotency_key) DO UPDATE SET"
                " trial_id = excluded.trial_id, reservation_id = excluded.reservation_id,"
                " request_json = excluded.request_json, dispatch_state = 'PENDING', created_at = excluded.created_at",
                (
                    request.idempotency_key,
                    experiment_id,
                    trial_id,
                    reservation_id,
                    _dumps(request),
                    "PENDING",
                    _utcnow(),
                ),
            )

    def release_reservation(self, reservation_id: str) -> None:
        with self._write():
            row = self._conn.execute(
                "SELECT settled FROM budget_reservations WHERE reservation_id = ?",
                (reservation_id,),
            ).fetchone()
            if row is None or row[0]:
                raise BudgetError("unknown or already-settled reservation")
            self._conn.execute(
                "DELETE FROM budget_reservation_details WHERE reservation_id = ?",
                (reservation_id,),
            )
            self._conn.execute(
                "DELETE FROM budget_reservations WHERE reservation_id = ?",
                (reservation_id,),
            )

    def get_execution_intent(self, idempotency_key: str) -> ExecutionIntent | None:
        row = self._conn.execute(
            "SELECT experiment_id, trial_id, reservation_id, request_json, dispatch_state"
            " FROM execution_intents WHERE idempotency_key = ?",
            (idempotency_key,),
        ).fetchone()
        if row is None:
            return None
        return ExecutionIntent(
            experiment_id=row[0],
            trial_id=row[1],
            reservation_id=row[2],
            request=ExecutionRequest(**json.loads(row[3])),
            dispatch_state=row[4],
        )

    def mark_execution_intent(self, idempotency_key: str, dispatch_state: str) -> None:
        allowed = {
            "PENDING",
            "DISPATCHING",
            "DISPATCHED",
            "COMPLETED",
            "UNCERTAIN",
            "START_FAILED",
        }
        if dispatch_state not in allowed:
            raise ValueError("invalid execution intent state")
        with self._write():
            cursor = self._conn.execute(
                "UPDATE execution_intents SET dispatch_state = ? WHERE idempotency_key = ?",
                (dispatch_state, idempotency_key),
            )
            if cursor.rowcount == 0:
                raise KeyError(f"unknown execution intent {idempotency_key}")

    def record_event(self, event: Event) -> None:
        event_id = event.event_id or uuid.uuid4().hex
        with self._write():
            self._conn.execute(
                "INSERT INTO events (event_id, experiment_id, kind, payload_json, created_at) VALUES (?, ?, ?, ?, ?)",
                (
                    event_id,
                    event.experiment_id,
                    event.kind,
                    _dumps(event.payload),
                    _utcnow(),
                ),
            )

    def append(self, event: Event) -> None:
        self.record_event(event)

    def list_events(self, experiment_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT event_id, kind, payload_json FROM events WHERE experiment_id = ? ORDER BY id",
            (experiment_id,),
        ).fetchall()
        return [
            {"event_id": row[0], "kind": row[1], "payload": json.loads(row[2])}
            for row in rows
        ]

    # --- promotion history ---

    def record_promotion(
        self, generation: int, action: str, from_hash: str | None, to_hash: str | None
    ) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO promotions (generation, action, from_hash, to_hash, created_at) VALUES (?, ?, ?, ?, ?)",
                (generation, action, from_hash, to_hash, _utcnow()),
            )
            self._conn.commit()

    def list_promotions(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT generation, action, from_hash, to_hash, created_at FROM promotions ORDER BY id"
        ).fetchall()
        return [
            {
                "generation": r[0],
                "action": r[1],
                "from_hash": r[2],
                "to_hash": r[3],
                "created_at": r[4],
            }
            for r in rows
        ]

    def close(self) -> None:
        self._conn.close()


def canonical_hash_of(payload: dict[str, Any]) -> str:
    # Uses the module-level canonical_hash imported from contracts.candidate;
    # registry.domain no longer re-exports it (F04 ruff F401 cleanup).
    return canonical_hash(payload)
