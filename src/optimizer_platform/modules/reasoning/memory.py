"""Experience memory for routing decisions.

Reuses the SQLite pattern of integrations/experience_memory: one file,
secret-stripped rows, no embeddings, no LLM. Records what method was chosen
for a task category and whether it verified, so verified policies can be
reused and unverified ones are never auto-promoted.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

_SECRET = re.compile(
    r"(token|key|secret|password|api[_-]?key)\s*[=:]\s*\S+", re.IGNORECASE
)


def _strip(text: str) -> str:
    return _SECRET.sub("[redacted]", text)


@dataclass(frozen=True)
class RoutingRecord:
    task_category: str
    method: str
    initial_budget: int
    final_budget: int
    tokens_used: int
    tool_calls: int
    tool_failures: int
    seconds: float
    verified: bool
    model_revision: str
    engine_config: str


_SCHEMA = """
CREATE TABLE IF NOT EXISTS routing (
    id INTEGER PRIMARY KEY,
    category TEXT NOT NULL,
    method TEXT NOT NULL,
    initial_budget INTEGER NOT NULL,
    final_budget INTEGER NOT NULL,
    tokens_used INTEGER NOT NULL,
    tool_calls INTEGER NOT NULL,
    tool_failures INTEGER NOT NULL,
    seconds REAL NOT NULL,
    verified INTEGER NOT NULL,
    model_revision TEXT NOT NULL,
    engine_config TEXT NOT NULL
);
"""


class RoutingMemory:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        # Private storage: 0o700 directories (setgid inheritance may raise the
        # group bit, never the permission bits) and an owner-only database file.
        self.db_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with sqlite3.connect(self.db_path) as con:
            con.executescript(_SCHEMA)
        self.db_path.chmod(0o600)

    def record(self, rec: RoutingRecord) -> None:
        with sqlite3.connect(self.db_path) as con:
            con.execute(
                "INSERT INTO routing (category, method, initial_budget, final_budget,"
                " tokens_used, tool_calls, tool_failures, seconds, verified,"
                " model_revision, engine_config) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    rec.task_category,
                    rec.method,
                    rec.initial_budget,
                    rec.final_budget,
                    rec.tokens_used,
                    rec.tool_calls,
                    rec.tool_failures,
                    rec.seconds,
                    int(rec.verified),
                    rec.model_revision,
                    _strip(rec.engine_config),
                ),
            )

    def recall(self, category: str) -> RoutingRecord | None:
        with sqlite3.connect(self.db_path) as con:
            row = con.execute(
                "SELECT category, method, initial_budget, final_budget, tokens_used,"
                " tool_calls, tool_failures, seconds, verified, model_revision,"
                " engine_config FROM routing WHERE category=? ORDER BY id DESC LIMIT 1",
                (category,),
            ).fetchone()
        if row is None:
            return None
        return RoutingRecord(
            task_category=row[0],
            method=row[1],
            initial_budget=row[2],
            final_budget=row[3],
            tokens_used=row[4],
            tool_calls=row[5],
            tool_failures=row[6],
            seconds=row[7],
            verified=bool(row[8]),
            model_revision=row[9],
            engine_config=row[10],
        )

    def promotable(self, category: str) -> RoutingRecord | None:
        """Only a verified record may be promoted; unverified stays None."""
        rec = self.recall(category)
        return rec if rec is not None and rec.verified else None
