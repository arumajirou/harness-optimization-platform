"""Recovery GoalRun adapter (v5.0 §3 hardened): objective-evidence criteria.

Dogfoods the existing :mod:`goal_run` controller (no duplicate goal logic).
Every criterion validates content/schema/exit-code — never mere non-emptiness
or self-reports (§3.2). SHA acceptance uses ``git merge-base --is-ancestor``
with checked exit codes (§3.1). No module-level global run context: evidence
paths and repo state are bound per :class:`RecoveryContext` (§3.4).
Progress fingerprint = HEAD + normalized diff digest + artifact digests (§3.3).
Checkpoints persist completed/pending/blocked/retries (§3.6).
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from optimizer_platform.modules.operations.goal_run import (
    Criterion,
    Decision,
    GoalRun,
    drive,
    make_turn,
)
from optimizer_platform.modules.operations.supervisor import OK_STATUS

RECOVERY_GOAL = "Complete P0 model restoration and residency enforcement with objective evidence"

# RP-04/A-04 defense in depth: the blacklist alone let pending/in_progress pass;
# the shared OK_STATUS allowlist (single source of truth in supervisor) decides.
_BAD_STATUS = {"failed", "error", "invalid", "rejected"}


def _load_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def json_criterion(name: str, run_dir: Path, required: Sequence[str],
                   expected_sha: str | None = None,
                   producer: str | None = None) -> Callable[[], bool]:
    """§3.2/§2 + RP-01/RP-04: required fields present; missing status is NOT
    success — status must be in the shared OK_STATUS allowlist (pending,
    in_progress and unknown states never pass). Optional candidate-SHA binding
    and producer identity enforcement."""

    def check() -> bool:
        data = _load_json(run_dir / name)
        if data is None or any(data.get(k) in (None, "", []) for k in required):
            return False
        if expected_sha is not None and str(data.get("reviewed_sha") or "").lower() != expected_sha.lower():
            return False
        if producer is not None and data.get("producer") != producer:
            return False
        if "status" in data:
            status = str(data["status"]).lower()
            return status in OK_STATUS and status not in _BAD_STATUS
        return data.get("verified") is True

    return check


def exit_log_criterion(name: str, run_dir: Path) -> Callable[[], bool]:
    """A red log (nonzero exit or 'failed' summary) never passes (§3.2)."""

    def check() -> bool:
        try:
            lines = [ln for ln in (run_dir / name).read_text(encoding="utf-8").splitlines() if ln.strip()]
        except OSError:
            return False
        return bool(lines) and "exit 0" in lines[-1] and "failed" not in lines[-1]

    return check


def sha_ancestor_criterion(record: str, ancestor: str, run_dir: Path, repo_root: Path) -> Callable[[], bool]:
    """§3.1: recorded SHA must be a valid commit that descends from ``ancestor``."""

    def check() -> bool:
        try:
            recorded = (run_dir / record).read_text(encoding="utf-8").strip().lower()
        except OSError:
            return False
        if len(recorded) != 40 or any(c not in "0123456789abcdef" for c in recorded):
            return False
        try:
            git = subprocess.run(
                ["git", "-C", str(repo_root), "merge-base", "--is-ancestor", ancestor.lower(), recorded],
                capture_output=True, timeout=15, check=False,
            )
            cat = subprocess.run(
                ["git", "-C", str(repo_root), "cat-file", "-t", recorded],
                capture_output=True, text=True, timeout=15, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return git.returncode == 0 and cat.returncode == 0 and cat.stdout.strip() == "commit"

    return check


def remote_readback_criterion(record: str, branch_record: str, run_dir: Path, repo_root: Path) -> Callable[[], bool]:
    def check() -> bool:
        try:
            recorded = (run_dir / record).read_text(encoding="utf-8").strip()
            branch = (run_dir / branch_record).read_text(encoding="utf-8").strip() or "HEAD"
        except OSError:
            return False
        if len(recorded) != 40:
            return False
        try:
            out = subprocess.run(
                ["git", "-C", str(repo_root), "ls-remote", "origin", branch],
                capture_output=True, text=True, timeout=15, check=False,
            )
            remote = out.stdout.split()[0] if out.stdout.split() else ""
        except (OSError, subprocess.TimeoutExpired, IndexError):
            return False
        return out.returncode == 0 and remote == recorded

    return check


def git_progress_fingerprint(repo_root: Path, run_dir: Path) -> str:
    """§3.3: HEAD + normalized diff digest + verified artifact digests."""
    try:
        head = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10, check=False
        ).stdout.strip()
        diff = subprocess.run(
            ["git", "-C", str(repo_root), "diff", "HEAD"], capture_output=True, timeout=10, check=False
        ).stdout
        status = subprocess.run(
            ["git", "-C", str(repo_root), "status", "--porcelain", "-uno"],
            capture_output=True, text=True, timeout=10, check=False,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return "unavailable"
    artifacts = sorted((p.name, hashlib.sha256(p.read_bytes()).hexdigest()[:16]) for p in run_dir.glob("*.json"))
    return json.dumps({"head": head, "diff": hashlib.sha256(diff).hexdigest(), "status": status, "artifacts": artifacts},
                      sort_keys=True)


@dataclass
class RecoveryContext:
    """Per-run binding (§3.4): no global state, no cross-run contamination."""

    run_dir: Path
    repo_root: Path
    completed: set[str] = field(default_factory=set)
    blocked: dict[str, str] = field(default_factory=dict)
    retries: dict[str, int] = field(default_factory=dict)

    def fingerprint(self) -> str:
        return git_progress_fingerprint(self.repo_root, self.run_dir)


def default_criteria(ctx: RecoveryContext) -> tuple[tuple[str, Callable[[], bool]], ...]:
    d, r = ctx.run_dir, ctx.repo_root
    return (
        ("model_identity_restoration",
         json_criterion("r32-canonical-verification.json", d, ["verified_configuration", "base_model_identity", "adapter_identity"])),
        ("residency_enforcement",
         sha_ancestor_criterion("RESIDENCY_SHA", "18b308f727563f03827a185a0ebfc9d47bf94151", d, r)),
        ("grafana_dashboard_ready", json_criterion("grafana-dashboard-status.json", d, ["uid", "registration"])),
        ("dynamic_exporter_ready",
         json_criterion("exporter-v3-verification.json", d, ["once_exit", "cpu_tests", "discovery"])),
        ("hermes_provider_prepared", json_criterion("hermes-provider-candidates.json", d, ["candidates", "validation"])),
        ("opencode_provider_prepared", json_criterion("opencode-provider-candidates.json", d, ["candidates", "validation"])),
        ("cpu_verification_complete", exit_log_criterion("final-pytest.log", d)),
        ("independent_review_done", json_criterion("independent-judge.json", d, ["verdict", "reviewed_sha"])),
        ("remote_readback_done", remote_readback_criterion("REMOTE_SHA_READBACK", "REMOTE_BRANCH", d, r)),
        ("deployment_package_prepared", json_criterion("deployment-package.json", d, ["scopes", "rollback"])),
    )


def build_recovery_goal(ctx: RecoveryContext,
                        criteria: Sequence[tuple[str, Callable[[], bool]]] | None = None) -> GoalRun:
    pairs = tuple(criteria) if criteria is not None else default_criteria(ctx)
    return GoalRun(
        goal=RECOVERY_GOAL,
        criteria=tuple(Criterion(name=name, passed=check) for name, check in pairs),
    )


def drive_with_transport(run: GoalRun, send: Callable[[str], str], fingerprint: Callable[[], str],
                         ledger: object | None = None, operation: str = "", scope: str = "",
                         target_sha: str = "") -> Decision:
    """§3.5-compatible: permission blockers stay task-local; independent criteria keep running.
    Approval is decided by the ledger (operation+scope+sha), never by body text (§3 T04)."""
    return drive(run, make_turn(send, fingerprint, ledger=ledger, operation=operation,
                                scope=scope, target_sha=target_sha))


def dump_checkpoint(run: GoalRun, ctx: RecoveryContext, path: Path) -> dict:
    """§3.6 resumable checkpoint."""
    ledger = {
        "goal": run.goal, "turns": run.turns, "no_progress": run.no_progress, "recoveries": run.recoveries,
        "run_dir": str(ctx.run_dir), "repo_root": str(ctx.repo_root),
        "unmet": list(run.unmet()), "completed": sorted(ctx.completed), "blocked": ctx.blocked,
        "retries": ctx.retries, "progress_fingerprint": ctx.fingerprint(),
        "history": [{"turn": t, "decision": d.value, "unmet": list(u)} for t, d, u in run.history],
    }
    path.write_text(json.dumps(ledger, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return ledger


def load_checkpoint(path: Path) -> RecoveryContext | None:
    """§2: checkpoints support actual restoration, not only serialization."""
    data = _load_json(path)
    if data is None:
        return None
    try:
        run_dir = Path(str(data["run_dir"]))
        repo_root = Path(str(data["repo_root"]))
    except KeyError:
        return None
    if not run_dir.is_dir() or not repo_root.is_dir():
        return None
    return RecoveryContext(
        run_dir=run_dir,
        repo_root=repo_root,
        completed=set(data.get("completed", [])),
        blocked=dict(data.get("blocked", {})),
        retries={str(k): int(v) for k, v in dict(data.get("retries", {})).items()},
    )