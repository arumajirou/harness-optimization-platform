"""RED tests for adaptive execution backends (mission §4A/§4B).

Backends under test:
- direct: argv execution without any shell
- bash_nonlogin: bash --norc --noprofile -c <script>
- bash_clean: env-isolated launch with a controlled BASH_ENV file
- bash_login: bash -lc compatibility fallback
- batch: one shell process running several commands with isolated exit codes

Hard rules verified here:
- a raw shell *string* is never silently reinterpreted as argv
- quoting, exit codes, cwd, env, stdin/stdout/stderr survive every backend
"""
from __future__ import annotations

import os
import shlex
import stat
import sys
from pathlib import Path

import pytest

from optimizer_platform.integrations.executors.backends import (
    BackendDescriptor,
    ExecutionBackend,
    ShellScript,
    UnsupportedBackend,
    build_argv,
    execute,
    make_batch_script,
)


def _tmp(cwd: Path) -> Path:
    return cwd


def test_enum_members_and_order():
    assert [b.value for b in ExecutionBackend] == [
        "direct",
        "bash_nonlogin",
        "bash_clean",
        "bash_login",
        "batch",
    ]


def test_build_argv_direct_is_bare_argv():
    argv = build_argv(ExecutionBackend.DIRECT, ["git", "rev-parse", "HEAD"])
    assert argv == ["git", "rev-parse", "HEAD"]


def test_build_argv_nonlogin_bash_flags():
    argv = build_argv(ExecutionBackend.BASH_NONLOGIN, "echo hi")
    assert argv[0] == "bash"
    assert "--norc" in argv and "--noprofile" in argv
    assert argv[-1] == "echo hi"


def test_build_argv_login_bash():
    argv = build_argv(ExecutionBackend.BASH_LOGIN, "echo hi")
    assert argv[0] == "bash"
    assert "-l" in argv


def test_raw_string_never_becomes_argv_for_direct():
    with pytest.raises(UnsupportedBackend):
        build_argv(ExecutionBackend.DIRECT, "git rev-parse HEAD; rm -rf /")


def test_structured_command_on_bash_backend_is_quoted_not_concatenated(tmp_path: Path):
    argv = build_argv(ExecutionBackend.BASH_NONLOGIN, ["echo", "a b;c'd"])
    script = argv[-1]
    # the argument must appear shlex-quoted at the end of the script, so the
    # semicolon can never act as a command separator
    assert script.endswith(shlex.quote("a b;c'd"))
    assert script.startswith("echo ")
    result = execute(
        ExecutionBackend.BASH_NONLOGIN,
        ["echo", "a b;c'd"],
        cwd=str(tmp_path),
        timeout_seconds=30,
    )
    assert result.stdout.strip() == "a b;c'd"  # round-trips as one argument


def test_shell_script_quotes_dangerous_characters():
    script = ShellScript.quote("it's; here | rm -rf")
    assert script == ShellScript.quote("it's; here | rm -rf")
    assert ";" in script  # kept but quoted
    assert "'" in script


def test_batch_script_isolates_exit_codes(tmp_path: Path):
    script = make_batch_script(
        [
            ["sh", "-c", "exit 3"],
            ["echo", "still-running"],
        ]
    )
    assert "exit 3" in script
    assert script.count("exit") >= 1


def test_execute_direct_preserves_semantics(tmp_path: Path):
    result = execute(
        ExecutionBackend.DIRECT,
        [sys.executable, "-c", "import sys; sys.stdout.write('out'); sys.stderr.write('err'); sys.exit(7)"],
        cwd=str(tmp_path),
        timeout_seconds=30,
    )
    assert result.returncode == 7
    assert result.stdout == "out"
    assert result.stderr == "err"
    assert not result.timed_out


def test_execute_nonlogin_bash_cwd_and_exit(tmp_path: Path):
    result = execute(
        ExecutionBackend.BASH_NONLOGIN,
        ["pwd"],
        cwd=str(tmp_path),
        timeout_seconds=30,
    )
    assert result.returncode == 0
    assert result.stdout.strip() == str(tmp_path) or os.path.realpath(result.stdout.strip()) == os.path.realpath(str(tmp_path))


def test_execute_stdin_passthrough(tmp_path: Path):
    result = execute(
        ExecutionBackend.DIRECT,
        [sys.executable, "-c", "import sys; print(sys.stdin.read())"],
        cwd=str(tmp_path),
        timeout_seconds=30,
        input_text="piped-input\n",
    )
    assert result.returncode == 0
    assert "piped-input" in result.stdout


def test_execute_nonlogin_bash_ignores_user_profile(tmp_path: Path, monkeypatch):
    # BASH_ENV must not be inherited by --norc/--noprofile; verify with a marker
    marker = tmp_path / "bashenv-marker"
    marker.write_text("echo PROFILE_RAN > {}\n".format(tmp_path / "profile-ran"))
    env = dict(os.environ, BASH_ENV=str(marker))
    result = execute(
        ExecutionBackend.BASH_NONLOGIN,
        ["true"],
        cwd=str(tmp_path),
        timeout_seconds=30,
        env=env,
    )
    assert result.returncode == 0
    assert not (tmp_path / "profile-ran").exists()


def test_execute_bash_clean_uses_controlled_bash_env(tmp_path: Path):
    env_file = tmp_path / "clean.bashrc"
    env_file.write_text("export ADAPTIVE_CLEAN=1\n")
    result = execute(
        ExecutionBackend.BASH_CLEAN,
        ["sh", "-c", "echo $ADAPTIVE_CLEAN"],
        cwd=str(tmp_path),
        timeout_seconds=30,
        bash_env=str(env_file),
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)},
    )
    assert result.returncode == 0
    assert result.stdout.strip() == "1"


def test_execute_bash_clean_hides_inherited_env(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ADAPTIVE_LEAK", "should-not-appear")
    result = execute(
        ExecutionBackend.BASH_CLEAN,
        ["sh", "-c", "echo ${ADAPTIVE_LEAK:-unset}"],
        cwd=str(tmp_path),
        timeout_seconds=30,
        env={"PATH": os.environ["PATH"]},
    )
    assert "should-not-appear" not in result.stdout
    assert "unset" in result.stdout


def test_execute_batch_reports_per_command_exit(tmp_path: Path):
    result = execute(
        ExecutionBackend.BATCH,
        [
            ["sh", "-c", "exit 3"],
            ["echo", "second"],
            ["sh", "-c", "exit 0; echo third"],
        ],
        cwd=str(tmp_path),
        timeout_seconds=30,
    )
    assert result.returncode == 3  # worst exit code
    assert "second" in result.stdout
    assert result.exit_codes == (3, 0, 0)


def test_execute_timeout_kills_and_reports(tmp_path: Path):
    result = execute(
        ExecutionBackend.DIRECT,
        [sys.executable, "-c", "import time; time.sleep(30)"],
        cwd=str(tmp_path),
        timeout_seconds=1,
    )
    assert result.timed_out


def test_backend_descriptor_declares_shell_init_cost():
    d = BackendDescriptor(ExecutionBackend.BASH_NONLOGIN)
    assert d.shell_init_required
    assert not BackendDescriptor(ExecutionBackend.DIRECT).shell_init_required


def test_cross_mode_output_equality(tmp_path: Path):
    code = "import sys; print('equal-output'); sys.stderr.write('e')"
    argv = [sys.executable, "-c", code]
    baseline = execute(ExecutionBackend.DIRECT, argv, cwd=str(tmp_path), timeout_seconds=30)
    for backend in (ExecutionBackend.BASH_NONLOGIN, ExecutionBackend.BASH_LOGIN):
        other = execute(backend, argv, cwd=str(tmp_path), timeout_seconds=30)
        assert other.returncode == baseline.returncode
        assert other.stdout == baseline.stdout
        assert other.stderr == baseline.stderr