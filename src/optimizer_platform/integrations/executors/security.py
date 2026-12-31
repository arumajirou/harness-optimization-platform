"""Execution authorization policy (mission cycle G §3).

Honest scope statement: a cwd allowlist is NOT a filesystem sandbox and
this module does not pretend otherwise.  What it enforces, fail-closed:

- ``strict`` mode requires an explicit root allowlist (missing config →
  violation, never silent permissiveness)
- cwd must resolve inside an allowed root
- the executable (resolved via PATH) must live in an allowed exe dir
- child environment is filtered to an explicit allowlist (secrets and
  ambient credentials are not inherited)
- ``ADAPTIVE_EXECUTOR_REQUIRE_ISOLATION=1`` fails closed: no OS-level
  filesystem/network namespace sandbox exists in this codebase, so a
  request for that guarantee is rejected instead of faked

Network and filesystem containment BEYOND path/exe/env limits remain
unavailable and are documented as such — they are not claimed.
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

ENV_SECURITY = "ADAPTIVE_EXECUTOR_SECURITY"
ENV_ROOTS = "ADAPTIVE_EXECUTOR_ALLOWED_ROOTS"
ENV_EXE_DIRS = "ADAPTIVE_EXECUTOR_EXE_DIRS"
ENV_ENV_ALLOWLIST = "ADAPTIVE_EXECUTOR_ENV_ALLOWLIST"
ENV_REQUIRE_ISOLATION = "ADAPTIVE_EXECUTOR_REQUIRE_ISOLATION"

DEFAULT_EXE_DIRS = (
    "/usr/bin",
    "/usr/local/bin",
    "/bin",
    "/sbin",
)
DEFAULT_ENV_ALLOWLIST = (
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
    "SYSTEMROOT",
    "ADAPTIVE_EXECUTOR_SRC",
    "ADAPTIVE_EXECUTOR_TELEMETRY",
)


class SecurityViolation(RuntimeError):
    """Fail-closed authorization failure; no process is spawned."""


@dataclass(frozen=True)
class SecurityPolicy:
    mode: str = "permissive"  # permissive | strict
    allowed_roots: tuple[Path, ...] = ()
    exe_dirs: tuple[Path, ...] = ()
    env_allowlist: frozenset[str] = field(default_factory=frozenset)

    @classmethod
    def from_env(cls, environ: dict[str, str] | None = None) -> SecurityPolicy:
        env = os.environ if environ is None else environ
        if env.get(ENV_REQUIRE_ISOLATION) == "1":
            raise SecurityViolation(
                "ADAPTIVE_EXECUTOR_REQUIRE_ISOLATION=1 requested, but no "
                "OS-level isolation (namespace/container) mechanism exists "
                "in this codebase — failing closed instead of faking it"
            )
        mode = env.get(ENV_SECURITY, "permissive")
        if mode not in {"permissive", "strict"}:
            raise SecurityViolation(f"unknown {ENV_SECURITY} mode: {mode!r}")
        roots_raw = env.get(ENV_ROOTS, "")
        roots = tuple(
            Path(part).resolve() for part in roots_raw.split(os.pathsep) if part
        )
        exe_raw = env.get(ENV_EXE_DIRS, "")
        exe_dirs = tuple(
            Path(part)
            for part in (
                exe_raw.split(os.pathsep) if exe_raw else list(DEFAULT_EXE_DIRS)
            )
            if part
        )
        allow_raw = env.get(ENV_ENV_ALLOWLIST, "")
        allowlist = frozenset(
            part
            for part in (
                allow_raw.split(",") if allow_raw else list(DEFAULT_ENV_ALLOWLIST)
            )
            if part
        )
        if mode == "strict" and not roots:
            raise SecurityViolation(
                f"strict mode requires {ENV_ROOTS} to be set (fail closed)"
            )
        return cls(
            mode=mode,
            allowed_roots=roots,
            exe_dirs=exe_dirs,
            env_allowlist=allowlist,
        )

    # -- enforcement ---------------------------------------------------------
    def check_cwd(self, cwd: str) -> None:
        if self.mode != "strict":
            return
        resolved = Path(cwd).resolve()
        if not any(
            resolved == root or root in resolved.parents for root in self.allowed_roots
        ):
            raise SecurityViolation(f"cwd {cwd!r} outside allowed roots")

    def check_executable(self, executable: str) -> None:
        if self.mode != "strict":
            return
        resolved_path = shutil.which(executable) or executable
        real = Path(resolved_path).resolve()
        if not any(
            real == exe or exe in real.parents for exe in self.exe_dirs
        ):
            raise SecurityViolation(
                f"executable {executable!r} resolves to {real} outside allowed dirs"
            )

    def filter_env(self, env: dict[str, str] | None) -> dict[str, str] | None:
        if self.mode != "strict":
            return env
        source = os.environ if env is None else env
        return {key: value for key, value in source.items() if key in self.env_allowlist}