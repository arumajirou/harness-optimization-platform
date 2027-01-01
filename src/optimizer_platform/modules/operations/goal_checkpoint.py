"""§6/§11 + R02: durable goal checkpoint — goal text, criterion IDs, EXECUTABLE
acceptance checks, budgets, history and identity state persist independently of
the model conversation and are reloaded after compaction (T11/T12).

R02 repair: the old loader replaced every criterion with ``lambda: False``, so a
run that passed before compaction could never complete again.  Criteria are now
rebound from a CriterionRegistry built from a validated manifest; unknown
criteria fail closed.  Without a registry the loader stays fail-closed (checks
return False) — never silently permissive.
"""
from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .goal_run import Criterion, Decision, GoalRun


class GoalCheckpointError(ValueError):
    """Fail-closed: checkpoint cannot be rebound to executable criteria."""


def _argv_check(argv: list[str]) -> Callable[[], bool]:
    import subprocess

    def check() -> bool:
        return subprocess.run(argv, check=False, capture_output=True, timeout=60).returncode == 0

    return check


@dataclass
class CriterionRegistry:
    """Rebinds criterion names to executable checks from a validated manifest.

    Manifest schema: {"criteria": {name: {"kind": "file", "path": ...} |
    {"kind": "command", "argv": [...]}}}.  Only these two kinds exist; anything
    else is refused (fail-closed), so a manifest can never smuggle arbitrary
    code into a restored run.
    """

    manifest_path: Path
    checks: dict[str, Callable[[], bool]]

    def __init__(self, manifest_path: Path):
        self.manifest_path = Path(manifest_path)
        data = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("criteria"), dict):
            raise GoalCheckpointError("criteria manifest must be an object with 'criteria'")
        checks: dict[str, Callable[[], bool]] = {}
        for name, spec in data["criteria"].items():
            if not isinstance(spec, dict):
                raise GoalCheckpointError(f"criterion {name!r}: spec must be an object")
            kind = spec.get("kind")
            if kind == "file":
                path = Path(str(spec.get("path", "")))

                def file_check(p: Path = path) -> bool:
                    return p.exists()

                checks[str(name)] = file_check
            elif kind == "command":
                argv = spec.get("argv")
                if not isinstance(argv, list) or not argv or any(not isinstance(a, str) for a in argv):
                    raise GoalCheckpointError(f"criterion {name!r}: argv must be a non-empty string list")
                argv_copy = list(argv)
                checks[str(name)] = _argv_check(argv_copy)
            else:
                raise GoalCheckpointError(f"criterion {name!r}: unknown kind {kind!r} (fail-closed)")
        self.checks = checks

    @property
    def manifest_hash(self) -> str:
        return hashlib.sha256(self.manifest_path.read_bytes()).hexdigest()

    def get(self, name: str) -> Callable[[], bool]:
        if name not in self.checks:
            raise GoalCheckpointError(f"unknown criterion {name!r} — fail-closed")
        return self.checks[name]


def save_goal_checkpoint(goal: GoalRun, path: Path, registry: CriterionRegistry | None = None,
                         repo_sha: str = "", failure_signature: str = "",
                         approval_state: str = "", evidence_identity: str = "") -> None:
    payload = {
        "goal": goal.goal,
        "criteria": [c.name for c in goal.criteria],
        "max_turns": goal.max_turns,
        "max_no_progress": goal.max_no_progress,
        "max_recoveries": goal.max_recoveries,
        "turns": goal.turns,
        "no_progress": goal.no_progress,
        "recoveries": goal.recoveries,
        "recovering": goal.recovering,
        "last_finish_reason": goal.last_finish_reason,
        "history": [[t, d.value, list(u)] for t, d, u in goal.history],
        "repo_sha": repo_sha or goal.repo_sha,
        "failure_signature": failure_signature or goal.failure_signature,
        "approval_state": approval_state or goal.approval_state,
        "evidence_identity": evidence_identity or goal.evidence_identity,
        "manifest_hash": registry.manifest_hash if registry else (goal.manifest_hash or ""),
        "registry": str(registry.manifest_path) if registry else "",
    }
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def load_goal_checkpoint(path: Path, registry: CriterionRegistry | None = None) -> GoalRun:
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    names = [str(n) for n in data["criteria"]]
    saved_manifest = str(data.get("manifest_hash", ""))
    if registry is None:
        # F02: a goal that needs criteria never continues with always-False
        # stand-ins; registry-less restore is an explicit refusal.
        if names:
            raise GoalCheckpointError(
                f"checkpoint requires a CriterionRegistry ({len(names)} criteria); "
                "refusing registry-less restore (no always-False stand-ins)")
        criteria: tuple[Criterion, ...] = ()
    else:
        # R02/F02: rebind executable checks; manifest drift is fail-closed.
        if saved_manifest and saved_manifest != registry.manifest_hash:
            raise GoalCheckpointError("criteria manifest changed since checkpoint (fail-closed)")
        criteria = tuple(Criterion(name=n, passed=registry.get(n)) for n in names)
    goal = GoalRun(
        goal=str(data["goal"]),
        criteria=criteria,
        max_turns=int(data["max_turns"]),
        max_no_progress=int(data["max_no_progress"]),
        max_recoveries=int(data["max_recoveries"]),
    )
    goal.turns = int(data["turns"])
    goal.no_progress = int(data["no_progress"])
    goal.recoveries = int(data["recoveries"])
    goal.recovering = bool(data["recovering"])
    goal.last_finish_reason = str(data.get("last_finish_reason", "UNKNOWN"))
    goal.repo_sha = str(data.get("repo_sha", ""))
    goal.failure_signature = str(data.get("failure_signature", ""))
    goal.approval_state = str(data.get("approval_state", ""))
    goal.evidence_identity = str(data.get("evidence_identity", ""))
    goal.manifest_hash = saved_manifest
    goal.history = [(int(t), Decision(str(d)), tuple(u)) for t, d, u in data.get("history", [])]
    return goal


def required_fields_intact(goal: GoalRun) -> bool:
    """§5.5 protected fields must survive: goal, criteria, budgets, history."""
    return bool(
        goal.goal
        and goal.criteria
        and goal.max_turns > 0
        and goal.max_no_progress > 0
        and all(isinstance(h, tuple) and len(h) == 3 for h in goal.history)
    )