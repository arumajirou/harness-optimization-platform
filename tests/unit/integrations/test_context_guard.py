import io
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from optimizer_platform.integrations.context_compression import guard
from optimizer_platform.interfaces.cli import context_guard as cli

SHA_A, SHA_B = "a" * 40, "b" * 40
NOISE = b"".join(
    b"2026-12-26T00:00:%02d INFO  poll queue\n" % (i % 60) for i in range(200)
)
FAILURE = (
    b"2026-12-26T00:07:00 ERROR task=TASK-481 connection refused\n"
    b"Traceback (most recent call last):\n"
    b'  File "/srv/app/db.py", line 88, in connect\n'
    b"ConnectionRefusedError: [Errno 111] Connection refused\n"
)
LOG = NOISE + FAILURE


def summary(_raw):
    return b"Log Summary\n"


def run(raw, tmp_path, **kwargs):
    kwargs.setdefault("summarize", summary)
    return guard.reduce_output(raw, tmp_path / "store", **kwargs)


def test_log_keeps_every_important_line_and_the_exact_original(tmp_path):
    result = run(LOG, tmp_path)

    assert result.reason == "log"
    assert len(result.output) < len(LOG)
    for line in FAILURE.splitlines():
        assert line in result.output
    assert result.raw_path.read_bytes() == LOG
    assert str(result.raw_path).encode() in result.output


def test_saved_original_is_private(tmp_path):
    path = run(LOG, tmp_path).raw_path

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700  # setgid may be inherited


def test_pytest_output_keeps_failure_locations(tmp_path):
    raw = (
        b"===== test session starts =====\n"
        + b"tests/test_ok.py ......\n" * 100
        + b"===== FAILURES =====\n>       assert 1 == 2\nE       assert 1 == 2\n\ntests/test_x.py:12: AssertionError\n"
        + b"FAILED tests/test_x.py::test_x - assert 1 == 2\n===== 1 failed, 600 passed in 1.0s =====\n"
    )
    result = run(raw, tmp_path)

    assert result.reason == "pytest"
    for line in (
        b"E       assert 1 == 2",
        b"tests/test_x.py:12: AssertionError",
        b"FAILED tests/test_x.py::test_x",
        b"1 failed, 600 passed",
    ):
        assert line in result.output


def test_git_log_keeps_each_commit_even_without_a_message(tmp_path):
    raw = (
        f"commit {SHA_A}\nAuthor: A <a@example.com>\nDate:   now\n\n"
        f"commit {SHA_B} (HEAD)\nAuthor: B <b@example.com>\nDate:   now\n\n    fix: subject\n\n    {'body ' * 300}\n"
    ).encode()
    result = run(raw, tmp_path)

    assert result.reason == "git_log"
    assert result.output.splitlines()[:2] == [
        SHA_A.encode(),
        f"{SHA_B} fix: subject".encode(),
    ]


@pytest.mark.parametrize(
    "raw",
    [
        b"def f():\n    return 1\n" * 200,
        f"commit {SHA_A}\n\n    s\n\ndiff --git a/x b/x\n".encode() + b"+line\n" * 500,
    ],
)
def test_source_and_diffs_are_never_reduced(tmp_path, raw):
    result = run(raw, tmp_path)

    assert (result.output, result.raw_path) == (raw, None)
    assert not (tmp_path / "store").exists()


def test_reading_a_saved_original_is_not_reduced_again(tmp_path):
    path = run(LOG, tmp_path).raw_path

    assert run(LOG, tmp_path, command=f"cat {path}").output == LOG


@pytest.mark.parametrize(
    "error",
    [OSError("missing"), subprocess.TimeoutExpired("rtk", 1), RuntimeError("exit 1")],
)
def test_reducer_failure_returns_the_original(tmp_path, error):
    def broken(_raw):
        raise error

    result = run(LOG, tmp_path, summarize=broken)
    assert (result.output, result.reason) == (LOG, "reducer_failed")


def test_unwritable_store_returns_the_original(tmp_path):
    (tmp_path / "store").write_text("a file, not a directory")

    assert run(LOG, tmp_path).output == LOG


def test_result_that_is_not_smaller_returns_the_original(tmp_path):
    assert run(LOG, tmp_path, summarize=lambda raw: raw + b"x").output == LOG


def test_cli_round_trips_bytes_when_rtk_is_absent(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    out = io.BytesIO()
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(LOG + b"\xff")))
    monkeypatch.setattr(sys, "stdout", SimpleNamespace(buffer=out))

    assert cli.main(["--store", str(tmp_path / "s")]) == 0
    assert out.getvalue() == LOG + b"\xff"


def test_hermes_plugin_replaces_only_reduced_terminal_output(tmp_path, monkeypatch):
    from optimizer_platform.integrations.harnesses import hermes_context_guard as plugin

    hooks = {}
    plugin.register(SimpleNamespace(register_hook=hooks.__setitem__))
    transform = hooks["transform_terminal_output"]
    monkeypatch.setenv("CONTEXT_GUARD_STORE", str(tmp_path / "store"))
    monkeypatch.setattr(guard, "rtk_log", summary)

    assert "TASK-481" in transform(command="run", output=LOG.decode(), returncode=1)
    assert transform(command="cat a.py", output="x = 1\n" * 500) is None


def test_hermes_plugin_loads_through_a_symlink_without_pythonpath(tmp_path):
    # The hermes launcher unsets PYTHONPATH and loads plugins by file location.
    link = tmp_path / "hermes_context_guard"
    link.symlink_to(
        Path(guard.__file__).parents[1] / "harnesses" / "hermes_context_guard"
    )
    code = (
        "import importlib.util, sys\n"
        "spec = importlib.util.spec_from_file_location('plugin', sys.argv[1])\n"
        "spec.loader.exec_module(importlib.util.module_from_spec(spec))\n"
    )
    completed = subprocess.run(
        [sys.executable, "-I", "-c", code, str(link / "__init__.py")],
        capture_output=True,
        text=True,
    )  # noqa: PLW1510

    assert completed.returncode == 0, completed.stderr
