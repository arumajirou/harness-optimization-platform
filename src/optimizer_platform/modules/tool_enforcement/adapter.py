"""UATEP v1.2 Step 4: runtime adapter — the enforcement point.

Config rendering (render_agent_config) is explicitly NOT enforcement; the
adapter's execute() is: authorize (fail-closed) -> resolve -> run (no shell)
-> evidence emission.
"""
from __future__ import annotations

import hashlib
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from .evidence import EvidenceStore
from .policy import Policy, PolicyGate
from .registry import ToolProber
from .router import RouteDecision


class EnforcementError(Exception):
    pass


@dataclass(frozen=True)
class ExecResult:
    tool: str
    argv: tuple[str, ...]
    exit_code: int
    stdout: str
    duration_ms: float


_TIMEOUT_S = 10.0


class RuntimeAdapter:
    def __init__(
        self,
        gate: PolicyGate,
        *,
        path_dirs: tuple[str, ...] = (),
        store: EvidenceStore | None = None,
    ) -> None:
        self._gate = gate
        self._prober = ToolProber(path_dirs=path_dirs) if path_dirs else ToolProber()
        self._store = store

    def execute(self, name: str, argv: list[str]) -> ExecResult:
        if not isinstance(argv, list) or not all(isinstance(a, str) for a in argv):
            raise EnforcementError("argv must be a list of strings (shell strings refused)")
        observed = None
        if name in self._gate.policy.pins:
            observed = self._prober.probe(name).version
        decision = self._gate.authorize(name, argv, observed_version=observed)
        if not decision.allowed:
            raise EnforcementError(decision.reason)
        probe = self._prober.probe(name)
        if not probe.found:
            raise EnforcementError("tool_unavailable")
        t0 = time.perf_counter()
        proc = subprocess.run(
            [probe.path, *argv],
            shell=False,
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_S,
        )
        duration_ms = (time.perf_counter() - t0) * 1000.0
        if self._store is not None:
            self._store.record(
                decision=RouteDecision(
                    category=f"tool:{name}",
                    chosen=name,
                    chosen_path=probe.path or "",
                    policy_version=decision.policy_version,
                    probed=(probe.path,),
                    used_fallback=False,
                ),
                exit_code=proc.returncode,
                stdout_sha256=hashlib.sha256(proc.stdout.encode()).hexdigest(),
                duration_ms=duration_ms,
            )
        return ExecResult(name, tuple(argv), proc.returncode, proc.stdout, duration_ms)


_KNOWN_AGENTS = ("hermes", "codex")


def render_agent_config(agent: str, policy: Policy) -> dict:
    """Generate agent hook configuration. CONFIG ONLY — consumes no authority
    by itself; enforcement is the adapter's execute() path."""
    if agent not in _KNOWN_AGENTS:
        raise ValueError(f"unknown agent: {agent}")
    return {
        "agent": agent,
        "policy_version": policy.version,
        "allowlist": sorted(policy.allow),
        "denylist": sorted(policy.deny),
        "pins": dict(policy.pins),
        "pre_execution_authorization": {
            "mode": "fail_closed",
            "enforced_by": "optimizer_platform.tool_enforcement.RuntimeAdapter.execute",
            "note": "config rendering is advisory; gate evaluation happens at execution",
        },
    }