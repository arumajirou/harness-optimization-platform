"""UATEP v1.2 T-V12-01: Tool Capability Registry prober (stdlib only).

Deterministic discovery of installed executables: resolution across PATH
directories, version capture with a bounded timeout, collision detection,
and rejection of path-like or shell-metacharacter names (no shell execution,
ever).
"""
from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass

_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")


@dataclass(frozen=True)
class ProbeResult:
    name: str
    found: bool
    path: str | None = None
    version: str | None = None
    collisions: tuple[str, ...] = ()


class ToolProber:
    """Probe executables without a shell; record identity for the registry."""

    def __init__(
        self,
        timeout: float = 2.0,
        path_dirs: tuple[str, ...] | None = None,
    ) -> None:
        self.timeout = timeout
        self._path_dirs = path_dirs

    def _search_dirs(self) -> list[str]:
        if self._path_dirs is not None:
            return list(self._path_dirs)
        return [d for d in os.environ.get("PATH", "").split(os.pathsep) if d]

    def probe(self, name: str) -> ProbeResult:
        if not _SAFE_NAME.match(name or ""):
            return ProbeResult(name=name, found=False)
        hits: list[str] = []
        seen: set[str] = set()
        for directory in self._search_dirs():
            candidate = os.path.join(directory, name)
            if not (os.path.isfile(candidate) and os.access(candidate, os.X_OK)):
                continue
            real = os.path.realpath(candidate)
            if real not in seen:
                seen.add(real)
                hits.append(real)
        if not hits:
            return ProbeResult(name=name, found=False)
        return ProbeResult(
            name=name,
            found=True,
            path=hits[0],
            version=self._version(hits[0]),
            collisions=tuple(hits[1:]),
        )

    def _version(self, path: str) -> str | None:
        try:
            proc = subprocess.run(
                [path, "--version"],
                capture_output=True,
                text=True,
                timeout=self.timeout,
                check=False,
            )
        except (subprocess.TimeoutExpired, OSError):
            return None
        if proc.returncode != 0:
            return None
        lines = (proc.stdout or "").strip().splitlines()
        return lines[0].strip() if lines else None