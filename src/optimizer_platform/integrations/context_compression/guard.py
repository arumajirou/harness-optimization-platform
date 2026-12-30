"""Reduce recognised tool output without losing key lines or the original.

Only pytest output, plain ``git log`` and log files are reduced.  Everything
else (source files, diffs, listings) and every failure returns the input as is.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

MIN_BYTES = 1000
_COMMIT = re.compile(rb"^commit ([0-9a-f]{40})\b.*$", re.MULTILINE)
_PYTEST = re.compile(
    rb"^=+ (test session starts|FAILURES|ERRORS|short test summary info) =+\s*$",
    re.MULTILINE,
)
_LOG_LINE = re.compile(
    rb"^\[?(\d{4}-\d\d-\d\d[T ]\d\d:\d\d|(TRACE|DEBUG|INFO|WARN|WARNING|ERROR|FATAL|CRITICAL)\b)"
)
_IMPORTANT = re.compile(
    rb"^E\s"
    rb"|^(FAILED|ERROR)\b"
    rb"|\b(ERROR|FATAL|CRITICAL)\b"
    rb"|^\s*Traceback "
    rb"|^\s*File \".+\", line \d+"
    rb"|^\S+\.py:\d+: "
    rb"|^\s*[\w.]*(Error|Exception)\b"
    rb"|\b[A-Z][A-Z0-9]+-\d+\b"
    rb"|^=+ .*\b(passed|failed|errors?)\b.* =+\s*$"
)


@dataclass(frozen=True)
class GuardResult:
    output: bytes
    reason: str
    raw_path: Path | None = None


def default_store() -> Path:
    configured = os.environ.get("CONTEXT_GUARD_STORE")
    if configured:
        return Path(configured)
    state = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state"
    return Path(state) / "optimizer-platform" / "context-guard"


def rtk_log(raw: bytes) -> bytes:
    return subprocess.run(
        ["rtk", "log"], input=raw, capture_output=True, timeout=10, check=True
    ).stdout


def classify(raw: bytes) -> str | None:
    if _COMMIT.match(raw):
        return None if b"\ndiff --" in raw else "git_log"
    if _PYTEST.search(raw):
        return "pytest"
    lines = [line for line in raw.splitlines() if line.strip()]
    if lines and 2 * sum(bool(_LOG_LINE.match(line)) for line in lines) >= len(lines):
        return "log"
    return None


def _commit_lines(raw: bytes) -> bytes:
    headers = list(_COMMIT.finditer(raw))
    ends = [header.start() for header in headers[1:]] + [len(raw)]
    lines = []
    for header, end in zip(headers, ends):
        subject = re.search(rb"^    (\S.*)$", raw[header.end() : end], re.MULTILINE)
        lines.append(header[1] + (b" " + subject[1] if subject else b""))
    return b"\n".join(lines)


def _with_important_lines(summary: bytes, raw: bytes) -> bytes:
    candidates = dict.fromkeys(
        line.rstrip() for line in raw.splitlines() if _IMPORTANT.search(line)
    )
    missing = [line for line in candidates if line not in summary]
    return b"\n".join(
        [summary.rstrip(), *([b"[KEPT LINES]", *missing] if missing else [])]
    )


def _save(raw: bytes, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # mkstemp creates the file as 0600; replace makes concurrent writers safe.
    descriptor, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(raw)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def reduce_output(
    raw: bytes,
    store: Path,
    *,
    command: str = "",
    summarize: Callable[[bytes], bytes] | None = None,
) -> GuardResult:
    """Return reduced output, or ``raw`` unchanged when reduction is not safe."""

    store = Path(store).absolute()
    if len(raw) < MIN_BYTES:
        return GuardResult(raw, "small")
    if str(store) in command:
        return GuardResult(raw, "reads_saved_original")
    kind = classify(raw)
    if kind is None:
        return GuardResult(raw, "unrecognised")
    path = store / f"{hashlib.sha256(raw).hexdigest()}.raw"
    try:
        body = (
            _commit_lines(raw)
            if kind == "git_log"
            else _with_important_lines((summarize or rtk_log)(raw), raw)
        )
        output = body + f"\n[full output: {path}]\n".encode()
        if len(output) >= len(raw):
            return GuardResult(raw, "not_smaller")
        _save(raw, path)
    except (OSError, subprocess.SubprocessError, RuntimeError):
        return GuardResult(raw, "reducer_failed")
    return GuardResult(output, kind, path)
