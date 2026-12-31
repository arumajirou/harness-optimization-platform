"""SystemdWorkerControl: production WorkerControl for the Runtime Supervisor.

Only the supervisor process uses this; routers never call it (ADR-RH-003).
Tests inject fakes via the ``_build_workers`` hook in the CLI.
"""

from __future__ import annotations

import subprocess


class SystemdWorkerControl:
    def __init__(self, prefix: tuple[str, ...] = ("systemctl", "--user")) -> None:
        self._prefix = list(prefix)

    def _run(self, action: str, unit: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            self._prefix + [action, unit], capture_output=True, check=True, timeout=120
        )

    def start(self, unit: str) -> None:
        self._run("start", unit)

    def stop(self, unit: str) -> None:
        self._run("stop", unit)

    def is_active(self, unit: str) -> bool:
        proc = subprocess.run(
            self._prefix + ["is-active", "--quiet", unit],
            capture_output=True,
            timeout=30,
            check=False,  # non-zero is the expected "not active" answer
        )
        return proc.returncode == 0
