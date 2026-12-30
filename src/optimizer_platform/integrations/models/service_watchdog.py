"""Restart local model services after abnormal exits, never after intentional stops.

The watchdog starts a target only when its health probe fails, its systemd unit
(if any) is not active, and no intentional-stop marker exists.  It never kills
processes.  Probing, starting, the clock and the unit query are injected, so
tests run with fakes and never launch a real server.

Any HTTP response from a probe counts as "listening", including 401: OpenCode
serve requires a password, and a rejected request still proves the process is up.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


@dataclass(frozen=True)
class WatchTarget:
    name: str
    health_url: str
    start_command: tuple[str, ...]
    unit: str | None = None
    max_restarts: int = 5
    base_backoff_seconds: float = 10.0

    def __post_init__(self) -> None:
        if not _NAME.fullmatch(self.name):
            raise ValueError("target name must be a short identifier")
        url = urlsplit(self.health_url)
        if url.scheme != "http" or url.hostname not in {
            "127.0.0.1",
            "localhost",
            "::1",
        }:
            raise ValueError("health_url must be a loopback http URL")
        if isinstance(self.start_command, (str, bytes)) or not self.start_command:
            raise ValueError("start_command must be a non-empty argument list")
        if self.max_restarts < 0 or self.base_backoff_seconds < 0:
            raise ValueError(
                "max_restarts and base_backoff_seconds must be non-negative"
            )
        object.__setattr__(self, "start_command", tuple(self.start_command))


@dataclass
class _TargetState:
    restarts: int = 0
    next_allowed: float = 0.0
    gave_up: bool = False


def probe_http(url: str, timeout: float = 2.0) -> bool:
    """True when the URL answers with any HTTP status; False when refused or silent."""

    try:
        with _OPENER.open(url, timeout=timeout):
            return True
    except urllib.error.HTTPError:
        return True
    except (urllib.error.URLError, OSError):
        return False


def systemd_is_active(unit: str) -> bool:
    result = subprocess.run(
        ["systemctl", "--user", "is-active", "--quiet", unit],
        check=False,
        capture_output=True,
        timeout=10,
    )
    return result.returncode == 0


def start_detached(command: Sequence[str]) -> None:
    """Start a command outside this process group; its output stays with the operator."""

    subprocess.Popen(
        list(command),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def load_watch_config(path: Path) -> tuple[Path, list[WatchTarget]]:
    values = json.loads(Path(path).read_text(encoding="utf-8"))
    if set(values) != {"state_dir", "targets"}:
        raise ValueError("watch config needs exactly state_dir and targets")
    targets = [
        WatchTarget(**{**item, "start_command": tuple(item["start_command"])})
        for item in values["targets"]
    ]
    return Path(values["state_dir"]), targets


class ServiceWatchdog:
    def __init__(
        self,
        state_dir: Path,
        targets: Sequence[WatchTarget],
        *,
        probe: Callable[[str], bool] = probe_http,
        start: Callable[[Sequence[str]], None] = start_detached,
        is_active: Callable[[str], bool] = systemd_is_active,
        clock: Callable[[], float] = time.time,
    ) -> None:
        names = [target.name for target in targets]
        if len(set(names)) != len(names):
            raise ValueError("target names must be unique")
        self.state_dir = Path(state_dir)
        self.targets = {target.name: target for target in targets}
        self.probe, self.start, self.is_active, self.clock = (
            probe,
            start,
            is_active,
            clock,
        )
        self.state_dir.mkdir(parents=True, exist_ok=True)
        (self.state_dir / "intent").mkdir(exist_ok=True)

    # --- operator intent -------------------------------------------------

    def intentional_stop(self, name: str) -> None:
        """Record that the operator stopped ``name`` on purpose; no restart follows."""

        self._target(name)
        self._intent(name).write_text(f"{self.clock()}\n", encoding="utf-8")
        self._event(name, "intent_stop_recorded")

    def resume(self, name: str) -> None:
        """Clear the intentional-stop marker and the restart budget."""

        self._target(name)
        self._intent(name).unlink(missing_ok=True)
        self._save(name, _TargetState())
        self._event(name, "resumed")

    # --- one supervision pass -------------------------------------------

    def check_once(self) -> dict[str, str]:
        return {name: self._check(target) for name, target in self.targets.items()}

    def _check(self, target: WatchTarget) -> str:
        state = self._load(target.name)
        if self._intent(target.name).exists():
            return "intentional_stop"
        if self.probe(target.health_url):
            if state.restarts or state.gave_up:
                self._event(target.name, "recovered", restarts=state.restarts)
            self._save(target.name, _TargetState())
            return "healthy"
        if state.gave_up:
            return "gave_up"
        if target.unit is not None and self.is_active(target.unit):
            # The unit is up but still loading or unhealthy; launching again would duplicate it.
            return "starting"
        now = self.clock()
        if now < state.next_allowed:
            return "waiting_backoff"
        if state.restarts >= target.max_restarts:
            state.gave_up = True
            self._save(target.name, state)
            self._event(
                target.name,
                "gave_up",
                restarts=state.restarts,
                reason="restart limit reached; run `resume` after fixing the cause",
            )
            return "gave_up"
        state.restarts += 1
        state.next_allowed = now + target.base_backoff_seconds * 2 ** (
            state.restarts - 1
        )
        self._save(target.name, state)
        self._event(target.name, "restart_attempt", attempt=state.restarts)
        try:
            self.start(target.start_command)
        except (
            Exception
        ) as exc:  # the command itself may contain secrets; record only the type  # noqa: BLE001
            self._event(target.name, "start_failed", error=type(exc).__name__)
            return "start_failed"
        return "restarted"

    # --- persistence -----------------------------------------------------

    def _target(self, name: str) -> WatchTarget:
        if name not in self.targets:
            raise KeyError(f"unknown target {name}")
        return self.targets[name]

    def _intent(self, name: str) -> Path:
        return self.state_dir / "intent" / f"{name}.stop"

    def _state_path(self, name: str) -> Path:
        return self.state_dir / f"{name}.json"

    def _load(self, name: str) -> _TargetState:
        path = self._state_path(name)
        if not path.exists():
            return _TargetState()
        return _TargetState(**json.loads(path.read_text(encoding="utf-8")))

    def _save(self, name: str, state: _TargetState) -> None:
        path = self._state_path(name)
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(asdict(state), sort_keys=True), encoding="utf-8"
        )
        os.replace(temporary, path)

    def _event(self, name: str, kind: str, **fields: Any) -> None:
        record = {"time": self.clock(), "target": name, "event": kind, **fields}
        with (self.state_dir / "history.jsonl").open("a", encoding="utf-8") as history:
            history.write(json.dumps(record, sort_keys=True) + "\n")
