"""SQLite-backed LeaseStore (runtime hardening Task 2, ADR-RH-002).

Shared by supervisor processes over one file; the store is the fencing
authority for GPU ownership. Follows the existing persistence patterns
(infrastructure implements a port; domain stays DB-free).
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import replace
from pathlib import Path

from optimizer_platform.modules.operations.gpu_lease_store import LeaseRecord

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS leases (
    token INTEGER PRIMARY KEY,
    model TEXT NOT NULL,
    vram_mib INTEGER NOT NULL,
    owner TEXT,
    expires_at REAL NOT NULL,
    in_use INTEGER NOT NULL,
    epoch INTEGER NOT NULL
);
INSERT OR IGNORE INTO meta (key, value) VALUES ('epoch', 0);
"""

#: Database-level invariant (J-01 repair): the exclusive single-GPU-writer
#: budget permits at most ONE active lease row. A unique index over a constant
#: expression rejects a second insert even if application-level checks race.
_SINGLE_ACTIVE_INDEX = "CREATE UNIQUE INDEX IF NOT EXISTS ux_single_active_lease ON leases((1))"

_INSERT_SQL = (
    "INSERT INTO leases (token, model, vram_mib, owner, expires_at,"
    " in_use, epoch, gpu_uuid, request_id, boot_id, issued_at, heartbeat_at, state)"
    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


class LeaseStoreError(RuntimeError):
    """The store cannot enforce its invariants; callers must fail closed."""

#: RT03 spec columns added by non-destructive migration (PRAGMA-checked).
_MIGRATION_COLUMNS = (
    ("gpu_uuid", "TEXT NOT NULL DEFAULT 'gpu-0'"),
    ("request_id", "TEXT"),
    ("boot_id", "TEXT NOT NULL DEFAULT 'boot-unknown'"),
    ("issued_at", "REAL NOT NULL DEFAULT 0"),
    ("heartbeat_at", "REAL NOT NULL DEFAULT 0"),
    ("state", "TEXT NOT NULL DEFAULT 'leased'"),
)


class SqliteLeaseStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(_SCHEMA)
            existing = {row["name"] for row in conn.execute("PRAGMA table_info(leases)")}
            for name, decl in _MIGRATION_COLUMNS:
                if name not in existing:
                    conn.execute(f"ALTER TABLE leases ADD COLUMN {name} {decl}")
            self._enforce_single_active_index(conn)

    def _enforce_single_active_index(self, conn: sqlite3.Connection) -> None:
        """Create the DB-level single-active-lease invariant (J-01).

        A legacy database that still holds two or more active rows violates the
        exclusive budget; the store fails closed instead of silently stealing a
        lease. Duplicate active rows must be resolved by the operator.
        """
        try:
            conn.execute(_SINGLE_ACTIVE_INDEX)
        except sqlite3.IntegrityError as exc:
            rows = conn.execute("SELECT token, model, epoch FROM leases").fetchall()
            raise LeaseStoreError(
                f"lease store invariant violated: {len(rows)} active leases "
                f"({[(r['token'], r['model']) for r in rows]}); resolve duplicates before use"
            ) from exc

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _row(self, row: sqlite3.Row) -> LeaseRecord:
        return LeaseRecord(
            token=row["token"],
            model=row["model"],
            vram_mib=row["vram_mib"],
            owner=row["owner"],
            expires_at=row["expires_at"],
            in_use=bool(row["in_use"]),
            epoch=row["epoch"],
            gpu_uuid=row["gpu_uuid"],
            request_id=row["request_id"],
            boot_id=row["boot_id"],
            issued_at=row["issued_at"],
            heartbeat_at=row["heartbeat_at"],
            state=row["state"],
        )

    def load(self) -> list[LeaseRecord]:
        with self._connect() as conn:
            return [self._row(r) for r in conn.execute("SELECT * FROM leases")]

    def put(self, record: LeaseRecord) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO leases (token, model, vram_mib, owner, expires_at,"
                " in_use, epoch, gpu_uuid, request_id, boot_id, issued_at, heartbeat_at, state)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    record.token,
                    record.model,
                    record.vram_mib,
                    record.owner,
                    record.expires_at,
                    int(record.in_use),
                    record.epoch,
                    record.gpu_uuid,
                    record.request_id,
                    record.boot_id,
                    record.issued_at,
                    record.heartbeat_at,
                    record.state,
                ),
            )

    def delete(self, token: int, epoch: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM leases WHERE token = ? AND epoch = ?", (token, epoch))
            return cur.rowcount > 0

    def next_epoch(self) -> int:
        with self._connect() as conn:
            conn.execute("UPDATE meta SET value = value + 1 WHERE key = 'epoch'")
            row = conn.execute("SELECT value FROM meta WHERE key = 'epoch'").fetchone()
            return int(row["value"])

    def try_acquire(
        self,
        candidate: LeaseRecord,
        *,
        now: float,
        busy_timeout_seconds: float = 5.0,
    ) -> LeaseRecord | None:
        """Atomic check-and-acquire under one ``BEGIN IMMEDIATE`` (J-01 repair).

        Sweep + exclusivity check + generation bump + insert run in a single
        write transaction, so concurrent processes/connections can never both
        pass the check. The single-active unique index is the database-level
        backstop (a plain INSERT — never ``OR REPLACE``, which would steal the
        existing row). ``SQLITE_BUSY`` is retried with a bounded deadline;
        every failure path rolls back and closes the connection (no leaked
        transactions). Returns ``None`` when the store is not empty (denied).
        """
        deadline = time.monotonic() + busy_timeout_seconds
        attempt = 0
        while True:
            conn = self._connect()
            conn.isolation_level = None  # explicit transaction control
            try:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.execute(
                        "DELETE FROM leases WHERE expires_at <= ? AND in_use = 0", (now,)
                    )
                    count = conn.execute("SELECT COUNT(*) FROM leases").fetchone()[0]
                    if count > 0:
                        conn.execute("ROLLBACK")
                        return None
                    conn.execute("UPDATE meta SET value = value + 1 WHERE key = 'epoch'")
                    epoch = int(
                        conn.execute("SELECT value FROM meta WHERE key = 'epoch'").fetchone()[0]
                    )
                    conn.execute(
                        _INSERT_SQL,
                        (
                            epoch,
                            candidate.model,
                            candidate.vram_mib,
                            candidate.owner,
                            candidate.expires_at,
                            int(candidate.in_use),
                            epoch,
                            candidate.gpu_uuid,
                            candidate.request_id,
                            candidate.boot_id,
                            candidate.issued_at,
                            candidate.heartbeat_at,
                            candidate.state,
                        ),
                    )
                    conn.execute("COMMIT")
                except BaseException:
                    try:
                        conn.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                    raise
                return replace(candidate, token=epoch, epoch=epoch)
            except sqlite3.IntegrityError:
                # Unique-index backstop: another writer committed first => denied.
                return None
            except sqlite3.OperationalError as exc:
                message = str(exc).lower()
                if ("busy" in message or "locked" in message) and time.monotonic() < deadline:
                    attempt += 1
                    time.sleep(min(0.05, 0.005 * attempt))
                    continue
                raise
            finally:
                conn.close()

    def takeover_stale(self, now: float) -> list[LeaseRecord]:
        with self._connect() as conn:
            stale = [self._row(r) for r in conn.execute(
                "SELECT * FROM leases WHERE expires_at <= ? AND in_use = 0", (now,)
            )]
            for rec in stale:
                conn.execute("DELETE FROM leases WHERE token = ? AND epoch = ?", (rec.token, rec.epoch))
            return stale
