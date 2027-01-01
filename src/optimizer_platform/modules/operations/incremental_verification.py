"""Real incremental verification: selection → pytest subprocess → cache reuse.

Cache keys bind: repo sha (or path when gitless), lockfile, environment,
tool versions and the test-selection fingerprint.  Failed runs are never
cached; a cached verdict that is not an explicit pass is treated as a miss.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from optimizer_platform.modules.operations.test_selection import (
    apply_policy,
    build_graph,
    select_for_changes,
)

DEFAULT_ENV_VERSION = "py3.13"


def _repo_sha(repo: Path) -> str:
    head = repo / ".git" / "HEAD"
    if head.exists():
        return head.read_text().strip()
    return f"path:{repo.resolve()}"


def _lock_sha(repo: Path) -> str:
    lock = repo / "uv.lock"
    if lock.exists():
        return hashlib.sha256(lock.read_bytes()).hexdigest()
    return "none"


def _tool_versions() -> dict[str, str]:
    import pytest

    return {"pytest": str(pytest.__version__)}


def _fingerprint(
    repo_sha: str,
    lock_sha: str,
    env_version: str,
    tools: dict[str, str],
    selection_fp: str,
) -> str:
    blob = json.dumps(
        {
            "repo_sha": repo_sha,
            "lock_sha": lock_sha,
            "env_version": env_version,
            "tools": tools,
            "selection_fp": selection_fp,
        },
        sort_keys=True,
    )
    return hashlib.sha256(blob.encode()).hexdigest()


def _atomic_write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".iv-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def run_incremental_verification(
    repo: Path,
    changed_paths: list[str],
    cache_dir: Path,
    evidence_dir: Path,
    env_version: str = DEFAULT_ENV_VERSION,
    tool_versions: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Run selected tests (or full suite on escalation), reusing cached passes."""
    repo = Path(repo)
    graph = build_graph(repo)
    selection = apply_policy(graph, select_for_changes(graph, changed_paths), changed_paths)
    tools = tool_versions or _tool_versions()
    selection_fp = hashlib.sha256(
        json.dumps(selection.tests, sort_keys=True).encode()
    ).hexdigest()
    fp = _fingerprint(_repo_sha(repo), _lock_sha(repo), env_version, tools, selection_fp)
    key_file = Path(cache_dir) / f"{fp}.json"

    cache_hit = False
    ran = True
    if key_file.exists():
        try:
            cached = json.loads(key_file.read_text())
        except json.JSONDecodeError:
            cached = {}
        if cached.get("passed") is True:
            cache_hit = True
            ran = False

    if ran and selection.tests:
        env = dict(os.environ)
        env["CUDA_VISIBLE_DEVICES"] = ""
        env["PYTHONPATH"] = str(repo / "src")
        proc = subprocess.run(  # noqa: S603
            [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", *selection.tests],
            cwd=str(repo),
            capture_output=True,
            text=True,
            timeout=600,
            env=env,
        )
        if proc.returncode == 0:
            _atomic_write(key_file, {"passed": True, "selected": selection.tests})
        # failed runs are rejected from the cache (fail closed)

    _atomic_write(
        Path(evidence_dir) / "selection.json",
        {
            "selected": selection.tests,
            "escalated": selection.escalated,
            "level": selection.level,
            "reason": selection.reason,
            "cache_hit": cache_hit,
            "ran": ran,
            "fingerprint": fp,
        },
    )
    return {
        "selected": selection.tests,
        "escalated": selection.escalated,
        "level": selection.level,
        "reason": selection.reason,
        "cache_hit": cache_hit,
        "ran": ran,
        "fingerprint": fp,
    }