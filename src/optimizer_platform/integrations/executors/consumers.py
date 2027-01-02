"""Consumer capability detection and honest integration classification.

Facts observed on this machine (2026-12-31):
- opencode v2.6.5, hermes v1.1.2+4809, codex-cli 0.180.0, dsh 0.1.0-rc.7
- hermes exposes ``-m/--provider`` model routing (verified live in the
  gateway acceptance run); none of the four exposes a verified native
  non-login-shell execution hook through its public CLI/config surface
- therefore shell-exec integration for these consumers is classified
  BLOCKED with an external-wrapper fallback plan — never "integrated"

This module invents no configuration keys.  It detects, classifies and
plans fallbacks only; third-party trees are never modified.
"""
from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass

Resolver = Callable[[str], "tuple[str | None, str | None]"]

_KNOWN_CONSUMERS = ("opencode", "hermes", "codex", "dsh")

_NO_HOOK_REASON = (
    "installed, but no verified native non-login shell execution hook; "
    "use the adaptive-executor external wrapper"
)

_HERMES_REASON = (
    "installed; model routing via -m/--provider is native (verified "
    "2026-12-31); no public shell-execution hook, external wrapper "
    "recommended"
)


@dataclass(frozen=True)
class ConsumerStatus:
    name: str
    installed: bool
    path: str | None
    version: str | None
    integration: str  # NATIVE | EXTERNAL_EXECUTOR | BLOCKED
    reason: str


@dataclass(frozen=True)
class FallbackPlan:
    mode: str  # none | external_wrapper
    executor: str | None
    consumers: tuple[str, ...]


def _default_resolver(name: str) -> tuple[str | None, str | None]:
    path = shutil.which(name)
    if path is None:
        return None, None
    try:
        completed = subprocess.run(
            [path, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        version_lines = (completed.stdout or completed.stderr).strip().splitlines()
        return path, version_lines[0] if version_lines else None
    except (OSError, subprocess.SubprocessError):
        return path, None


def detect_consumers(
    *, resolver: Resolver | None = None, names: tuple[str, ...] = _KNOWN_CONSUMERS
) -> dict[str, ConsumerStatus]:
    resolve = resolver or _default_resolver
    statuses: dict[str, ConsumerStatus] = {}
    for name in names:
        path, version = resolve(name)
        if path is None:
            statuses[name] = ConsumerStatus(
                name=name,
                installed=False,
                path=None,
                version=None,
                integration="BLOCKED",
                reason="not installed",
            )
        elif name == "hermes":
            statuses[name] = ConsumerStatus(
                name=name,
                installed=True,
                path=path,
                version=version,
                integration="BLOCKED",
                reason=_HERMES_REASON,
            )
        else:
            statuses[name] = ConsumerStatus(
                name=name,
                installed=True,
                path=path,
                version=version,
                integration="BLOCKED",
                reason=_NO_HOOK_REASON,
            )
    return statuses


def fallback_plan(status: ConsumerStatus) -> FallbackPlan:
    if not status.installed:
        return FallbackPlan(mode="none", executor=None, consumers=())
    return FallbackPlan(
        mode="external_wrapper",
        executor="adaptive-executor",
        consumers=(status.name,),
    )