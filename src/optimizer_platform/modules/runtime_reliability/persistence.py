"""Recovery state persistence: the recovery state machine survives crashes.
State is written atomically (tmp + rename) after every transition; a corrupt
state file fails closed (never silently restarts at STARTING)."""
from __future__ import annotations

import fcntl
import json
import os
import tempfile
from pathlib import Path

from .state import (
    ALLOWED,
    IllegalTransition,
    RecoveryApprovalAuthority,
    RecoveryStateMachine,
)


class RecoveryStateCorruptError(Exception):
    pass


class RecoveryStateConflictError(Exception):
    pass


class PersistentRecoveryStateMachine(RecoveryStateMachine):
    MAX_HISTORY = 100

    def __init__(
        self,
        path: Path,
        state: str = "STARTING",
        history: list[str] | None = None,
        approval_authority: RecoveryApprovalAuthority | None = None,
    ):
        super().__init__(approval_authority=approval_authority)
        if state not in ALLOWED:
            raise RecoveryStateCorruptError(f"unknown state: {state!r}")
        if history is not None and (
            not isinstance(history, list)
            or any(not isinstance(item, str) or item not in ALLOWED for item in history)
        ):
            raise RecoveryStateCorruptError("history must be a list of known state names")
        self.path = Path(path)
        self.state = state
        self.history: list[str] = list(history or [])[-self.MAX_HISTORY :]

    def transition(self, to: str, approval_token: str | None = None) -> None:
        if to not in ALLOWED.get(self.state, set()):
            raise IllegalTransition(f"{self.state} -> {to} is forbidden")
        if self.state == "BLOCKED" and to == "RECOVERING":
            authority = self.approval_authority
            if authority is None or approval_token is None or not authority.consume(
                approval_token, self.state, to
            ):
                raise IllegalTransition("BLOCKED -> RECOVERING requires a valid one-time operator approval")
        next_history = (self.history + [to])[-self.MAX_HISTORY :]
        with self._file_lock():
            persisted = self._read_current()
            if persisted is not None and persisted != (self.state, self.history):
                raise RecoveryStateConflictError("recovery state changed since this instance loaded")
            if persisted is None and (self.state != "STARTING" or self.history):
                raise RecoveryStateConflictError("persisted recovery state was removed")
            self._save(to, next_history)
        self.state = to
        self.history = next_history

    @classmethod
    def load(
        cls,
        path: Path,
        approval_authority: RecoveryApprovalAuthority | None = None,
    ) -> PersistentRecoveryStateMachine:
        try:
            fd = os.open(Path(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            with os.fdopen(fd, "r", encoding="utf-8") as fh:
                d = json.load(fh)
            if not isinstance(d, dict):
                raise TypeError("root must be an object")
            state = d["state"]
            history = d.get("history", [])
            if not isinstance(state, str):
                raise TypeError("state must be a string")
            if not isinstance(history, list) or any(
                not isinstance(item, str) or item not in ALLOWED for item in history
            ):
                raise TypeError("history must be a list of known state names")
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            raise RecoveryStateCorruptError(f"recovery state unreadable: {exc}") from exc
        if state not in ALLOWED:
            raise RecoveryStateCorruptError(f"unknown state in persisted file: {state!r}")
        return cls(Path(path), state=state, history=history, approval_authority=approval_authority)

    def _save(self, state: str, history: list[str]) -> None:
        payload = json.dumps({"state": state, "history": history}, sort_keys=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{self.path.name}.", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as tmp:
                os.fchmod(tmp.fileno(), 0o600)
                tmp.write(payload)
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp_name, self.path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

    def _read_current(self) -> tuple[str, list[str]] | None:
        if not self.path.exists():
            return None
        current = type(self).load(self.path)
        return current.state, current.history

    def _file_lock(self):
        lock_path = self.path.with_name(self.path.name + ".lock")
        fd = os.open(
            lock_path,
            os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        return _LockedFile(fd)


class _LockedFile:
    def __init__(self, fd: int):
        self.fd = fd

    def __enter__(self):
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *_exc):
        fcntl.flock(self.fd, fcntl.LOCK_UN)
        os.close(self.fd)
