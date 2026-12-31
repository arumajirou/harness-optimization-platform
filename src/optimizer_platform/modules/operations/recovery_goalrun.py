"""Recovery GoalRun adapter: objective-evidence criteria for the P0 recovery.

Dogfoods the existing :mod:`goal_run` controller (no duplicate goal logic).
Criteria are objective artifact checks — never the agent's self-report.
The work-state fingerprint for progress is the repository's HEAD + status,
via :func:`git_snapshot`, wired through :func:`goal_run.make_turn` when a
real agent transport is injected.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

from optimizer_platform.modules.operations.goal_run import (
    Criterion,
    Decision,
    GoalRun,
    drive,
    make_turn,
)

RECOVERY_GOAL = "Complete P0 model restoration and residency enforcement with objective evidence"

#: Objective criteria for the recovery, each bound to concrete evidence.
DEFAULT_CRITERIA: tuple[tuple[str, Callable[[], bool]], ...] = (
    ("model_identity_restoration", lambda: _nonempty_json_file("r32-canonical-verification.json")),
    ("residency_enforcement", lambda: _sha_at_least("18b308f727563f03827a185a0ebfc9d47bf94151", "RESIDENCY_SHA")),
    ("grafana_dashboard_ready", lambda: _nonempty_file("grafana-dashboard-status.json")),
    ("dynamic_exporter_ready", lambda: _nonempty_file("exporter-v3-verification.json")),
    ("hermes_provider_prepared", lambda: _nonempty_file("hermes-provider-candidates.json")),
    ("opencode_provider_prepared", lambda: _nonempty_file("opencode-provider-candidates.json")),
    ("cpu_verification_complete", lambda: _test_log_green("final-pytest.log")),
    ("independent_review_done", lambda: _nonempty_json_file("independent-judge.json")),
    ("remote_readback_done", lambda: _sha_matches_remote("REMOTE_SHA_READBACK")),
    ("deployment_package_prepared", lambda: _nonempty_file("deployment-package.json")),
)


class _Ctx:
    """Evidence directory and repo root resolved once per adapter use."""

    def __init__(self, run_dir: Path, repo_root: Path) -> None:
        self.run_dir = run_dir
        self.repo_root = repo_root


_CTX: _Ctx | None = None


def configure(run_dir: Path, repo_root: Path) -> None:
    global _CTX
    _CTX = _Ctx(run_dir, repo_root)


def _artifact(name: str) -> Path:
    assert _CTX is not None, "configure(run_dir, repo_root) first"
    return _CTX.run_dir / name


def _nonempty_file(name: str) -> bool:
    try:
        return _artifact(name).stat().st_size > 0
    except OSError:
        return False


def _nonempty_json_file(name: str) -> bool:
    if not _nonempty_file(name):
        return False
    try:
        json.loads(_artifact(name).read_text(encoding="utf-8"))
        return True
    except (OSError, ValueError):
        return False


def _test_log_green(name: str) -> bool:
    try:
        text = _artifact(name).read_text(encoding="utf-8")
    except OSError:
        return False
    return "exit 0" in text and "failed" not in text.splitlines()[-1]


def _record(name: str) -> str:
    try:
        return _artifact(name).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


_GIT_ORDER = {"18b308f727563f03827a185a0ebfc9d47bf94151": 18, "226920d1f5cb3b01032b04eebfbc766dc0911996": 0}


def _sha_at_least(sha: str, record: str) -> bool:
    current = _record(record)
    return bool(current) and _GIT_ORDER.get(current, 99) >= _GIT_ORDER.get(sha, 99)


def _sha_matches_remote(record: str) -> bool:
    current = _record(record)
    if not current:
        return False
    branch = _record("REMOTE_BRANCH") or "HEAD"
    try:
        assert _CTX is not None
        out = subprocess.run(
            ["git", "-C", str(_CTX.repo_root), "ls-remote", "origin", branch],
            capture_output=True, text=True, timeout=15, check=False,
        )
        remote = out.stdout.split()[0] if out.stdout.split() else ""
    except (OSError, subprocess.TimeoutExpired, IndexError):
        return False
    return bool(remote) and remote == current


def git_snapshot(repo_root: Path | None = None) -> str:
    """Work-state fingerprint: HEAD plus porcelain status (progress signal)."""
    root = str(repo_root) if repo_root else (_CTX.repo_root if _CTX else ".")
    try:
        head = subprocess.run(
            ["git", "-C", root, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10, check=False
        ).stdout.strip()
        status = subprocess.run(
            ["git", "-C", root, "status", "--porcelain"], capture_output=True, text=True, timeout=10, check=False
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return "unavailable"
    return f"{head}\n{status}"


def build_recovery_goal(
    run_dir: Path,
    repo_root: Path,
    criteria: Sequence[tuple[str, Callable[[], bool]]] | None = None,
) -> GoalRun:
    configure(run_dir, repo_root)
    pairs = tuple(criteria) if criteria is not None else DEFAULT_CRITERIA
    return GoalRun(
        goal=RECOVERY_GOAL,
        criteria=tuple(Criterion(name=name, passed=check) for name, check in pairs),
    )


def drive_with_transport(
    run: GoalRun,
    send: Callable[[str], str],
    repo_root: Path,
) -> Decision:
    """Drive the recovery with an injected agent transport (make_turn wiring)."""
    return drive(run, make_turn(send, lambda: git_snapshot(repo_root)))


def dump_ledger(run: GoalRun, path: Path) -> dict:
    ledger = {
        "goal": run.goal,
        "turns": run.turns,
        "no_progress": run.no_progress,
        "recoveries": run.recoveries,
        "unmet": list(run.unmet()),
        "history": [
            {"turn": t, "decision": d.value, "unmet": list(u)} for t, d, u in run.history
        ],
    }
    path.write_text(json.dumps(ledger, indent=1) + "\n", encoding="utf-8")
    return ledger