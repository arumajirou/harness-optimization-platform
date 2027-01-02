"""P03/P04 operational RED controls: real incremental verification with cache reuse."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from optimizer_platform.modules.operations.incremental_verification import (
    run_incremental_verification,
)


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    src = tmp_path / "src" / "pkg" / "core"
    src.mkdir(parents=True)
    (src / "alpha.py").write_text("VALUE = 1\n")
    tests = tmp_path / "tests" / "unit"
    tests.mkdir(parents=True)
    (tests / "test_alpha.py").write_text(
        "from pkg.core.alpha import VALUE\n\n\ndef test_alpha():\n    assert VALUE == 1\n"
    )
    (tests / "test_other.py").write_text("def test_other(): assert True\n")
    return tmp_path


def test_first_run_miss_runs_selected(repo: Path, tmp_path: Path) -> None:
    res = run_incremental_verification(
        repo, ["src/pkg/core/alpha.py"], tmp_path / "cache", tmp_path / "ev"
    )
    assert res["cache_hit"] is False
    assert res["ran"] is True
    assert "tests/unit/test_alpha.py" in res["selected"]


def test_second_run_cache_hit_skips_rerun(repo: Path, tmp_path: Path) -> None:
    cache, ev = tmp_path / "cache", tmp_path / "ev"
    run_incremental_verification(repo, ["src/pkg/core/alpha.py"], cache, ev)
    res = run_incremental_verification(repo, ["src/pkg/core/alpha.py"], cache, ev)
    assert res["cache_hit"] is True
    assert res["ran"] is False


def test_lockfile_change_invalidates(repo: Path, tmp_path: Path) -> None:
    cache, ev = tmp_path / "cache", tmp_path / "ev"
    run_incremental_verification(repo, ["src/pkg/core/alpha.py"], cache, ev)
    (repo / "uv.lock").write_text("hash=1\n")
    res = run_incremental_verification(repo, ["src/pkg/core/alpha.py"], cache, ev)
    assert res["cache_hit"] is False


def test_unknown_dependency_full_suite(repo: Path, tmp_path: Path) -> None:
    res = run_incremental_verification(
        repo, ["src/pkg/unknown.py"], tmp_path / "cache", tmp_path / "ev"
    )
    assert res["escalated"] is True
    assert res["selected"]  # full suite


def test_env_version_change_invalidates(repo: Path, tmp_path: Path) -> None:
    cache, ev = tmp_path / "cache", tmp_path / "ev"
    run_incremental_verification(repo, ["src/pkg/core/alpha.py"], cache, ev, env_version="py3.13")
    res = run_incremental_verification(
        repo, ["src/pkg/core/alpha.py"], cache, ev, env_version="py3.12"
    )
    assert res["cache_hit"] is False


def test_evidence_json_written(repo: Path, tmp_path: Path) -> None:
    ev = tmp_path / "ev"
    run_incremental_verification(repo, ["src/pkg/core/alpha.py"], tmp_path / "cache", ev)
    data = json.loads((ev / "selection.json").read_text())
    assert data["selected"] and data["cache_hit"] is False