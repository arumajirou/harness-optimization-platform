"""Recovery state persistence: the recovery state machine survives crashes.
State is written atomically (tmp + rename) after every transition; a corrupt
state file fails closed (never silently restarts at STARTING)."""
from __future__ import annotations

import json
import os
from pathlib import Path

from .state import ALLOWED, RecoveryStateMachine


class RecoveryStateCorruptError(Exception):
    pass


class PersistentRecoveryStateMachine(RecoveryStateMachine):
    MAX_HISTORY = 100

    def __init__(self, path: Path, state: str = "STARTING", history: list[str] | None = None):
        super().__init__()
        if state not in ALLOWED:
            raise RecoveryStateCorruptError(f"unknown state: {state!r}")
        self.path = Path(path)
        self.state = state
        self.history: list[str] = list(history or [])[-self.MAX_HISTORY :]

    def transition(self, to: str) -> None:
        super().transition(to)
        self.history.append(to)
        if len(self.history) > self.MAX_HISTORY:
            self.history = self.history[-self.MAX_HISTORY :]
        self._save()

    @classmethod
    def load(cls, path: Path) -> PersistentRecoveryStateMachine:
        try:
            d = json.loads(Path(path).read_text())
            state = d["state"]
            history = list(d.get("history", []))
        except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
            raise RecoveryStateCorruptError(f"recovery state unreadable: {exc}") from exc
        if state not in ALLOWED:
            raise RecoveryStateCorruptError(f"unknown state in persisted file: {state!r}")
        return cls(Path(path), state=state, history=history)

    def _save(self) -> None:
        payload = json.dumps({"state": self.state, "history": self.history}, sort_keys=True)
        tmp = self.path.with_suffix(".state.tmp")
        tmp.write_text(payload)
        os.replace(tmp, self.path)
