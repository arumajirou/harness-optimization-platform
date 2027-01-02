"""F04 (Issue #18): independent lint/type/artifact/lock verification runner.

``scripts/dev_verify.py`` runs each check (pytest, ruff lint, mypy typecheck,
documentation artifact collation, uv.lock digest drift) as an independent
subprocess, stores every exit value in a machine-readable JSON evidence file,
and exits non-zero when any check fails.  A skip never counts as PASS: with
``--require-no-skip`` any skipped test fails the pytest check.

These tests build throwaway fixture projects under ``tmp_path`` and measure
the real tools (system pytest, pinned ruff, pinned mypy) against them.
Required tooling is on PATH; when it is missing the tests fail loudly instead
of skipping (skip != PASS, and the system suite must not grow skips).
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DEV_VERIFY = REPO_ROOT / "scripts" / "dev_verify.py"
CHECK_DOCS = REPO_ROOT / "scripts" / "check_docs.py"

# The repo's own ruff scope (pyproject [tool.ruff]) is mirrored into fixtures
# so that fixture verdicts do not depend on ruff's broad default rule set.
_FIXTURE_RUFF_SELECT = ["E4", "E7", "E9", "F"]


def _require_tool(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        pytest.fail(
            f"{name} is not on PATH; F04 requires the pinned toolchain "
            "(see docs/implementation/DEV_VERIFY.md). Failing instead of "
            "skipping because a skip is not a pass."
        )
    # debt3 allowlist: pytest.fail() always raises (NoReturn), but pytest is
    # unresolved in the pinned tools venv so mypy cannot see it; the ignore is
    # a runtime no-op.
    return path  # type: ignore[return-value]


RUFF = _require_tool("ruff")
MYPY = _require_tool("mypy")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _artifact_stub() -> str:
    """A docs-artifact checker that reuses the repo's real link scanner."""
    stub = (
        "import sys\n"
        "from pathlib import Path\n"
        f"sys.path.insert(0, {str(REPO_ROOT / 'scripts')!r})\n"
        "from check_docs import scan_markdown_links\n"
        "checked, missing = scan_markdown_links(Path(sys.argv[1]))\n"
        "print(f'links: {checked} checked / {len(missing)} missing')\n"
        "for entry in missing:\n"
        "    print(f'missing: {entry}')\n"
        "sys.exit(1 if missing else 0)\n"
    )
    return stub


def _build_project(tmp_path: Path, *, docs_broken: bool = False) -> Path:
    """Minimal clean fixture project: one passing test, typed src, docs, lock."""
    root = tmp_path / "proj"
    _write(
        root / "pyproject.toml",
        "[tool.ruff.lint]\nselect = ["
        + ", ".join(f'"{r}"' for r in _FIXTURE_RUFF_SELECT)
        + "]\n",
    )
    _write(
        root / "src" / "demo" / "__init__.py",
        "def add(a: int, b: int) -> int:\n    return a + b\n",
    )
    _write(
        root / "tests" / "test_demo.py",
        "from demo import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n",
    )
    docs = "[home](../README.md)\n" if not docs_broken else "[missing](nowhere.md)\n"
    _write(root / "docs" / "index.md", docs)
    _write(root / "README.md", "# fixture\n")
    _write(root / "uv.lock", 'version = 1\n\n[[package]]\nname = "demo"\n')
    return root


def _artifact_command(project: Path) -> list[str]:
    stub_path = project / "artifact_check.py"
    _write(stub_path, _artifact_stub())
    return [sys.executable, str(stub_path), str(project / "docs")]


def _run_dev_verify(
    project: Path,
    extra: list[str] | None = None,
    *,
    evidence: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    evidence_path = (
        evidence if evidence is not None else project / "var" / "evidence.json"
    )
    cmd = [
        sys.executable,
        str(DEV_VERIFY),
        "--project-root",
        str(project),
        "--evidence",
        str(evidence_path),
        "--python",
        sys.executable,
        "--ruff",
        RUFF,
        "--mypy",
        MYPY,
        "--pytest-targets",
        "tests",
        "--typecheck-targets",
        "src/demo",
        "--artifact-command",
        " ".join(_artifact_command(project)),
        "--lock",
        str(project / "uv.lock"),
    ]
    if extra:
        cmd.extend(extra)
    return subprocess.run(  # noqa: PLW1510
        cmd, capture_output=True, text=True, timeout=600, cwd=str(REPO_ROOT)
    )


def _load_evidence(project: Path) -> dict:
    path = project / "var" / "evidence.json"
    assert path.exists(), f"evidence JSON was not written: {path}"
    return json.loads(path.read_text(encoding="utf-8"))


def test_green_every_check_passes_on_clean_fixture(tmp_path):
    project = _build_project(tmp_path)
    proc = _run_dev_verify(project)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    evidence = _load_evidence(project)
    checks = evidence["checks"]
    for name in ("pytest", "lint", "typecheck", "artifact", "lock"):
        assert checks[name]["exit_code"] == 0, (name, checks[name])
        assert checks[name]["verdict"] == "pass", (name, checks[name])
    assert checks["pytest"]["skipped"] == 0
    assert evidence["overall_exit"] == 0


def test_broken_artifact_fails_only_the_artifact_check(tmp_path):
    project = _build_project(tmp_path, docs_broken=True)
    proc = _run_dev_verify(project)
    assert proc.returncode == 1
    evidence = _load_evidence(project)
    checks = evidence["checks"]
    assert checks["artifact"]["exit_code"] == 1
    assert checks["artifact"]["verdict"] == "fail"
    # Independence: one failure must not hide the other checks' verdicts.
    for name in ("pytest", "lint", "typecheck", "lock"):
        assert checks[name]["verdict"] == "pass", (name, checks[name])
    assert "missing" in checks["artifact"]["output_tail"]


def test_lint_violation_fails_the_lint_check(tmp_path):
    project = _build_project(tmp_path)
    _write(project / "src" / "demo" / "dirty.py", "import os\n")
    proc = _run_dev_verify(project)
    assert proc.returncode == 1
    evidence = _load_evidence(project)
    checks = evidence["checks"]
    assert checks["lint"]["exit_code"] != 0
    assert checks["lint"]["verdict"] == "fail"
    for name in ("pytest", "typecheck", "artifact", "lock"):
        assert checks[name]["verdict"] == "pass", (name, checks[name])


def test_type_violation_fails_the_typecheck_check(tmp_path):
    project = _build_project(tmp_path)
    _write(
        project / "src" / "demo" / "typey.py",
        "def leak(x: int) -> str:\n    return x\n",
    )
    proc = _run_dev_verify(project)
    assert proc.returncode == 1
    evidence = _load_evidence(project)
    checks = evidence["checks"]
    assert checks["typecheck"]["exit_code"] != 0
    assert checks["typecheck"]["verdict"] == "fail"
    for name in ("pytest", "lint", "artifact", "lock"):
        assert checks[name]["verdict"] == "pass", (name, checks[name])


def test_required_sdk_skip_fails_when_no_skip_allowed(tmp_path):
    project = _build_project(tmp_path)
    _write(
        project / "tests" / "test_sdk_skip.py",
        "import pytest\n\n"
        'pytest.importorskip("definitely_missing_sdk_module_xyz")\n\n\n'
        "def test_never_runs():\n    assert True\n",
    )
    # skip != PASS: with --require-no-skip the job fails even though pytest exits 0.
    proc = _run_dev_verify(project, ["--require-no-skip"])
    assert proc.returncode == 1
    evidence = _load_evidence(project)
    checks = evidence["checks"]["pytest"]
    assert checks["raw_exit_code"] == 0
    assert checks["skipped"] >= 1
    assert checks["verdict"] == "fail"
    # Without the gate the same fixture is a plain pass (SDK-optional job).
    proc2 = _run_dev_verify(project, evidence=project / "var" / "evidence2.json")
    assert proc2.returncode == 0


def test_lock_digest_mismatch_fails_the_lock_check(tmp_path):
    project = _build_project(tmp_path)
    wrong = "0" * 64
    proc = _run_dev_verify(project, ["--lock-expected-digest", wrong])
    assert proc.returncode == 1
    evidence = _load_evidence(project)
    lock_check = evidence["checks"]["lock"]
    assert lock_check["verdict"] == "fail"
    assert lock_check["digest_before"] == _sha256(project / "uv.lock")
    for name in ("pytest", "lint", "typecheck", "artifact"):
        assert evidence["checks"][name]["verdict"] == "pass", (
            name,
            evidence["checks"][name],
        )
    # A matching recorded digest passes.
    proc2 = _run_dev_verify(
        project,
        ["--lock-expected-digest", _sha256(project / "uv.lock")],
        evidence=project / "var" / "evidence2.json",
    )
    assert proc2.returncode == 0


def test_lock_drift_during_run_fails_the_lock_check(tmp_path):
    project = _build_project(tmp_path)
    # The artifact command rewrites the lock file mid-run: real drift, measured.
    drift_script = project / "drift_artifact.py"
    _write(
        drift_script,
        "import sys\nfrom pathlib import Path\n"
        "lock = Path(sys.argv[1])\n"
        "lock.write_text(lock.read_text(encoding='utf-8') + '# drifted\\n', encoding='utf-8')\n"
        "sys.exit(0)\n",
    )
    stub = _artifact_command(project)
    proc = _run_dev_verify(
        project,
        [
            "--artifact-command",
            " ".join([sys.executable, str(drift_script), str(project / "uv.lock")]),
        ],
    )
    assert proc.returncode == 1
    evidence = _load_evidence(project)
    checks = evidence["checks"]
    assert checks["lock"]["verdict"] == "fail"
    assert checks["lock"]["digest_before"] != checks["lock"]["digest_after"]
    assert stub  # default artifact command was replaced; artifact check still ran
    assert checks["artifact"]["verdict"] == "pass"


def test_missing_tool_is_a_failure_not_a_skip(tmp_path):
    project = _build_project(tmp_path)
    cmd = [
        sys.executable,
        str(DEV_VERIFY),
        "--project-root",
        str(project),
        "--evidence",
        str(project / "var" / "evidence.json"),
        "--python",
        sys.executable,
        "--ruff",
        str(tmp_path / "no-such-ruff"),
        "--mypy",
        MYPY,
        "--pytest-targets",
        "tests",
        "--typecheck-targets",
        "src/demo",
        "--artifact-command",
        " ".join(_artifact_command(project)),
        "--lock",
        str(project / "uv.lock"),
    ]
    proc = subprocess.run(
        cmd, capture_output=True, text=True, timeout=600, cwd=str(REPO_ROOT)
    )  # noqa: PLW1510
    assert proc.returncode == 1
    evidence = _load_evidence(project)
    checks = evidence["checks"]
    assert checks["lint"]["verdict"] == "fail"
    assert checks["lint"]["exit_code"] != 0
    assert checks["typecheck"]["verdict"] == "pass"
