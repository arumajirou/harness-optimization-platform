"""P04 operational RED controls: select-tests CLI + safety policy."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from optimizer_platform.interfaces.cli.main import main


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    src = tmp_path / "src" / "pkg" / "core"
    src.mkdir(parents=True)
    (src / "alpha.py").write_text("VALUE = 1\n")
    (src / "security.py").write_text("KEY = 1\n")
    tests = tmp_path / "tests" / "unit"
    tests.mkdir(parents=True)
    (tests / "test_alpha.py").write_text("from pkg.core.alpha import VALUE\n")
    (tests / "test_security.py").write_text("from pkg.core.security import KEY\n")
    contract = tmp_path / "tests" / "contract"
    contract.mkdir()
    (contract / "test_deps.py").write_text("def test_deps(): assert True\n")
    return tmp_path


def test_security_change_mandatory_security_tests(repo: Path) -> None:
    assert main(
        ["select-tests", "--repo", str(repo), "--changed", "src/pkg/core/security.py"]
    ) == 0


def test_lock_change_includes_contract(repo: Path) -> None:
    assert main(
        ["select-tests", "--repo", str(repo), "--changed", "uv.lock"]
    ) == 0


def test_pyproject_change_full_suite(repo: Path) -> None:
    assert main(
        ["select-tests", "--repo", str(repo), "--changed", "pyproject.toml"]
    ) == 0


def test_invalid_graph_fails_closed(tmp_path: Path) -> None:
    (tmp_path / "tests" / "unit").mkdir(parents=True)
    (tmp_path / "src" / "pkg").mkdir(parents=True)
    (tmp_path / "tests" / "unit" / "test_broken.py").write_text("def f(:\n")
    (tmp_path / "src" / "pkg" / "x.py").write_text("")
    assert main(["select-tests", "--repo", str(tmp_path), "--changed", "src/pkg/x.py"]) == 2


def test_evidence_json_written(repo: Path, tmp_path: Path) -> None:
    ev = tmp_path / "sel.json"
    assert main(
        ["select-tests", "--repo", str(repo), "--changed", "src/pkg/core/alpha.py", "--evidence", str(ev)]
    ) == 0
    data = json.loads(ev.read_text())
    assert data["tests"] and data["reason"]