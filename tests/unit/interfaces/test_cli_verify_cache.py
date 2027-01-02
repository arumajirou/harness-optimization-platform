"""CLI round-trip tests for the verify-cache subcommand (v2.1 §B)."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from optimizer_platform.interfaces.cli.main import main


@pytest.fixture()
def git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "--allow-empty", "-q", "-m", "x"],
        cwd=repo,
        check=True,
    )
    (repo / "uv.lock").write_text("lock\n")
    (repo / "pyproject.toml").write_text("[project]\n")
    return repo


def test_record_then_check_roundtrip(git_repo: Path, tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    assert main(
        ["verify-cache", "record", "--repo", str(git_repo), "--cache-dir", str(cache), "--selection", "tests/a.py"]
    ) == 0
    assert main(
        ["verify-cache", "check", "--repo", str(git_repo), "--cache-dir", str(cache), "--selection", "tests/a.py", "--expect", "passed"]
    ) == 0


def test_check_miss_on_selection_change(git_repo: Path, tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    main(["verify-cache", "record", "--repo", str(git_repo), "--cache-dir", str(cache), "--selection", "tests/a.py"])
    assert main(
        ["verify-cache", "check", "--repo", str(git_repo), "--cache-dir", str(cache), "--selection", "tests/b.py", "--expect", "passed"]
    ) == 1


def test_failed_record_does_not_satisfy_expect_passed(git_repo: Path, tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    main(["verify-cache", "record", "--repo", str(git_repo), "--cache-dir", str(cache), "--status", "failed"])
    assert main(
        ["verify-cache", "check", "--repo", str(git_repo), "--cache-dir", str(cache), "--expect", "passed"]
    ) == 1