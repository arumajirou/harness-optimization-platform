"""Replay recorded attempts: what would "stop at the same failure" have saved, and what lost?"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .memory import ExperienceMemory


@dataclass(frozen=True)
class Attempt:
    run: str
    task: str
    stage: str
    attempt: int
    given: str
    report: str
    passed: bool
    seconds: float | None = None


def replay(attempts: Iterable[Attempt], db: Path) -> dict[str, Any]:
    """Attempts must be in the order in which they ran. `db` must be a new file."""
    if db.exists():
        raise ValueError(f"{db} exists already")
    memory = ExperienceMemory(db)
    stopped: set[tuple[str, str, str]] = set()
    total = saved = kept = 0
    seconds = 0.0
    lost: list[str] = []
    for item in attempts:
        total += 1
        key = (item.run, item.task, item.stage)
        if key in stopped:
            saved += 1
            seconds += item.seconds or 0.0
            if item.passed:
                lost.append("/".join(key))
            continue
        kept += item.passed
        if memory.record(
            *key, item.attempt, item.given, item.report, item.passed, seconds=item.seconds
        ):
            stopped.add(key)
    return {
        "attempts": total,
        "stopped_series": len(stopped),
        "saved_attempts": saved,
        "saved_seconds": seconds,
        "kept_passes": kept,
        "lost_passes": lost,
    }
