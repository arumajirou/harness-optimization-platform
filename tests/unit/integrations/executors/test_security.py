"""Tests for the fail-closed execution authorization policy (§3).

Scope honesty: path/exe/env authorization only — NO claim of filesystem
or network sandboxing (the module fails closed when isolation is
demanded but unavailable).
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from optimizer_platform.integrations.executors.security import (
    SecurityPolicy,
    SecurityViolation,
)


def test_permissive_is_default_and_inert(tmp_path: Path):
    policy = SecurityPolicy.from_env({"ADAPTIVE_EXECUTOR_SECURITY": "permissive"})
    policy.check_cwd(str(tmp_path))  # no roots needed
    policy.check_executable("true")
    assert policy.filter_env({"PATH": "/x", "SECRET": "y"}) == {"PATH": "/x", "SECRET": "y"}


def test_strict_without_roots_fails_closed():
    with pytest.raises(SecurityViolation, match="fail closed|requires"):
        SecurityPolicy.from_env({"ADAPTIVE_EXECUTOR_SECURITY": "strict"})


def test_require_isolation_fails_closed_no_fake_sandbox():
    with pytest.raises(SecurityViolation, match="failing closed"):
        SecurityPolicy.from_env({"ADAPTIVE_EXECUTOR_REQUIRE_ISOLATION": "1"})


def test_strict_cwd_enforcement(tmp_path: Path):
    allowed = tmp_path / "in"
    allowed.mkdir()
    outside = tmp_path / "out"
    outside.mkdir()
    policy = SecurityPolicy.from_env({
        "ADAPTIVE_EXECUTOR_SECURITY": "strict",
        "ADAPTIVE_EXECUTOR_ALLOWED_ROOTS": str(allowed),
    })
    policy.check_cwd(str(allowed))
    with pytest.raises(SecurityViolation, match="outside allowed roots"):
        policy.check_cwd(str(outside))


def test_strict_executable_restriction(tmp_path: Path):
    policy = SecurityPolicy.from_env({
        "ADAPTIVE_EXECUTOR_SECURITY": "strict",
        "ADAPTIVE_EXECUTOR_ALLOWED_ROOTS": str(tmp_path),
        "ADAPTIVE_EXECUTOR_EXE_DIRS": "/nonexistent-dir",
    })
    with pytest.raises(SecurityViolation, match="outside allowed dirs"):
        policy.check_executable("true")
    ok_policy = SecurityPolicy.from_env({
        "ADAPTIVE_EXECUTOR_SECURITY": "strict",
        "ADAPTIVE_EXECUTOR_ALLOWED_ROOTS": str(tmp_path),
    })
    ok_policy.check_executable("true")  # default dirs include /usr/bin


def test_strict_env_filter_strips_secrets(tmp_path: Path):
    policy = SecurityPolicy.from_env({
        "ADAPTIVE_EXECUTOR_SECURITY": "strict",
        "ADAPTIVE_EXECUTOR_ALLOWED_ROOTS": str(tmp_path),
        "ADAPTIVE_EXECUTOR_ENV_ALLOWLIST": "PATH",
    })
    filtered = policy.filter_env({"PATH": "/usr/bin", "API_KEY": "s3cret", "HOME": "/h"})
    assert filtered == {"PATH": "/usr/bin"}


def test_executor_integration_strict(tmp_path: Path, monkeypatch):
    from optimizer_platform.integrations.executors.adaptive_executor import (
        AdaptiveExecutor,
        AdaptiveTask,
        ExecutorPolicy,
    )

    allowed = tmp_path / "work"
    allowed.mkdir()
    monkeypatch.setenv("ADAPTIVE_EXECUTOR_SECURITY", "strict")
    monkeypatch.setenv("ADAPTIVE_EXECUTOR_ALLOWED_ROOTS", str(allowed))
    monkeypatch.setenv("ADAPTIVE_EXECUTOR_ENV_ALLOWLIST", "PATH,HOME")
    monkeypatch.setenv(
        "ADAPTIVE_EXECUTOR_EXE_DIRS",
        f"/usr/bin:/usr/local/bin:{Path(sys.executable).parent}:"
        f"{Path(sys.executable).resolve().parent}",
    )
    monkeypatch.setenv("ADAPTIVE_LEAK_TEST", "should-not-appear")
    ex = AdaptiveExecutor(policy=ExecutorPolicy())
    # outside cwd → violation before any spawn
    with pytest.raises(SecurityViolation):
        ex.run([AdaptiveTask(id="x", command=["true"])], cwd=str(tmp_path))
    # inside cwd → runs; env filtered inside the child
    report = ex.run(
        [
            AdaptiveTask(
                id="y",
                command=[sys.executable, "-c", "import os; print(os.environ.get('ADAPTIVE_LEAK_TEST','absent'))"],
            )
        ],
        cwd=str(allowed),
    )
    assert report.statuses["y"] == "SUCCEEDED"
    assert "absent" in str(report.outcomes["y"]["stdout"])


def test_permissive_executor_unchanged(tmp_path: Path, monkeypatch):
    from optimizer_platform.integrations.executors.adaptive_executor import (
        AdaptiveExecutor,
        AdaptiveTask,
    )

    monkeypatch.delenv("ADAPTIVE_EXECUTOR_SECURITY", raising=False)
    monkeypatch.delenv("ADAPTIVE_EXECUTOR_ALLOWED_ROOTS", raising=False)
    ex = AdaptiveExecutor()
    report = ex.run([AdaptiveTask(id="z", command=["true"])], cwd=str(tmp_path))
    assert report.statuses["z"] == "SUCCEEDED"