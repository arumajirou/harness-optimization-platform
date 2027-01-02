"""Adaptive execution backends for structured commands (mission §4A/§4B).

Design rules (enforced by tests in tests/unit/integrations/executors/):

- ``direct`` runs an argv vector with no shell at all; a raw shell *string*
  is never silently reinterpreted as argv (``UnsupportedBackend``).
- Bash backends quote structured argv with :mod:`shlex` so separators in
  arguments cannot become shell syntax.
- ``bash_nonlogin`` strips ``BASH_ENV`` from the child environment so user
  profile hooks cannot run; ``bash_clean`` launches through ``env -i`` with
  an explicitly controlled environment and optional BASH_ENV file.
- ``bash_login`` exists only as a compatibility fallback.
- ``batch`` runs several commands in one shell process, isolating each
  command's exit code and reporting the worst one.
- Timeouts kill the whole child process group; no orphans survive.
"""
from __future__ import annotations

import os
import selectors
import shlex
import signal
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any

_BATCH_MARKER = "__ADAPTIVE_BATCH_RC_"


class ExecutionBackend(Enum):
    DIRECT = "direct"
    BASH_NONLOGIN = "bash_nonlogin"
    BASH_CLEAN = "bash_clean"
    BASH_LOGIN = "bash_login"
    BATCH = "batch"


class UnsupportedBackend(ValueError):
    """The requested command shape is not allowed for this backend."""


class ShellScript:
    @staticmethod
    def quote(argument: str) -> str:
        return shlex.quote(argument)

    @staticmethod
    def join(command: Sequence[str]) -> str:
        return " ".join(shlex.quote(part) for part in command)


@dataclass(frozen=True)
class BackendDescriptor:
    backend: ExecutionBackend

    @property
    def shell_init_required(self) -> bool:
        return self.backend is not ExecutionBackend.DIRECT

    @property
    def supports_structured_argv(self) -> bool:
        return True


def _as_script(command: Sequence[str] | str) -> str:
    if isinstance(command, str):
        return command
    return ShellScript.join(command)


def _require_sequence(backend: ExecutionBackend, command: object) -> Sequence[str]:
    if not isinstance(command, (list, tuple)) or any(
        not isinstance(part, str) or not part for part in command
    ):
        raise UnsupportedBackend(
            f"{backend.value} requires a non-empty argv sequence of non-empty strings"
        )
    return command


def build_argv(
    backend: ExecutionBackend, command: Sequence[str] | str
) -> list[str]:
    """Build the process argv for ``command`` under ``backend``."""
    if backend is ExecutionBackend.DIRECT:
        if isinstance(command, str):
            raise UnsupportedBackend(
                "direct backend never reinterprets a shell string as argv; "
                "pass an argv sequence or an explicit bash backend"
            )
        return list(_require_sequence(backend, command))
    if backend is ExecutionBackend.BATCH:
        if isinstance(command, str):
            raise UnsupportedBackend("batch backend requires a list of commands")
        return ["bash", "--norc", "--noprofile", "-c", make_batch_script(command)]
    script = _as_script(command)
    if backend is ExecutionBackend.BASH_LOGIN:
        return ["bash", "-l", "-c", script]
    # BASH_NONLOGIN and BASH_CLEAN share the no-rc/no-profile launch shape;
    # the environment policy differs and is applied by execute().
    return ["bash", "--norc", "--noprofile", "-c", script]


def make_batch_script(commands: Sequence[Sequence[str] | str]) -> str:
    if not commands:
        raise UnsupportedBackend("batch requires at least one command")
    lines = ["set +e"]
    for index, command in enumerate(commands):
        if isinstance(command, str):
            body = command
        else:
            body = ShellScript.join(_require_sequence(ExecutionBackend.BATCH, command))
        lines.append(body)
        lines.append(f'echo "{_BATCH_MARKER}{index}=$?" >&2')
    lines.append("exit 0")
    return "\n".join(lines)


@dataclass(frozen=True)
class ExecOutcome:
    returncode: int | None
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    exit_codes: tuple[int, ...] | None = None

    @property
    def succeeded(self) -> bool:
        return not self.timed_out and self.returncode == 0


def _child_env(
    backend: ExecutionBackend, env: Mapping[str, str] | None, bash_env: str | None
) -> dict[str, str] | None:
    if backend is ExecutionBackend.BASH_CLEAN:
        controlled = dict(env or {})
        if bash_env:
            controlled["BASH_ENV"] = bash_env
        return controlled
    if env is None and backend is not ExecutionBackend.BASH_CLEAN:
        inherited = dict(os.environ)
        if backend is ExecutionBackend.BASH_NONLOGIN:
            inherited.pop("BASH_ENV", None)
        return inherited
    sanitized = dict(env or {})
    if backend is ExecutionBackend.BASH_NONLOGIN:
        sanitized.pop("BASH_ENV", None)
    return sanitized


def _run_argv(
    argv: list[str],
    *,
    cwd: str,
    timeout_seconds: float,
    env: Mapping[str, str] | None,
    input_text: str | None,
    marks: dict[str, tuple[int, int]] | None = None,
) -> tuple[int | None, bytes, bytes, bool]:
    def _mark(name: str, start: int) -> None:
        if marks is not None:
            marks[name] = (start, _mono_ns())

    start = _mono_ns()
    process = subprocess.Popen(
        argv,
        cwd=cwd,
        env=env,
        stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    _mark("process_create", start)
    timed_out = False
    start = _mono_ns()
    try:
        stdout, stderr = process.communicate(
            input=input_text.encode("utf-8") if input_text is not None else None,
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired:
        timed_out = True
        _mark("timeout_detected", time.monotonic_ns())
        termination_start = time.monotonic_ns()
        _kill_group(process)
        _mark("termination", termination_start)
        # Bounded drain (audit 2026-12-31g): after SIGKILL of the process
        # group, a grandchild that escaped via setsid may still hold the
        # pipe write ends.  Never block forever: one TOTAL monotonic
        # deadline covers the post-kill communicate and the non-blocking
        # drain alike.  command_exec keeps spanning the ORIGINAL start —
        # resetting it here would misreport the execution window.
        drain_deadline = time.monotonic() + DRAIN_TIMEOUT_SECONDS
        drain_start = time.monotonic_ns()
        try:
            stdout, stderr = process.communicate(
                timeout=max(0.1, drain_deadline - time.monotonic())
            )
        except subprocess.TimeoutExpired:
            stdout, stderr = _drain_bounded(
                process, max(0.0, drain_deadline - time.monotonic())
            )
        _mark("drain", drain_start)
        # separately bounded cleanup budget: reap so returncode is set
        # and no zombie remains
        cleanup_start = time.monotonic_ns()
        try:
            process.wait(timeout=REAP_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:  # pragma: no cover - SIGKILL is final
            pass
        _mark("cleanup", cleanup_start)
    _mark("command_exec", start)
    return process.returncode, stdout or b"", stderr or b"", timed_out


DRAIN_TIMEOUT_SECONDS = 5.0
REAP_TIMEOUT_SECONDS = 0.5


def _drain_bounded(
    process: subprocess.Popen[bytes], timeout_seconds: float
) -> tuple[bytes, bytes]:
    """Non-blocking best-effort drain of both pipes within a deadline.

    Used only after the process group was SIGKILLed and a standard
    ``communicate(timeout=...)`` still could not reach EOF (e.g. an
    escaped grandchild holds the write end).  Whatever cannot be drained
    in time is closed; the caller already has ``timed_out=True``.
    """
    deadline = time.monotonic() + timeout_seconds
    collected: dict[str, bytearray] = {"out": bytearray(), "err": bytearray()}
    streams: dict[str, Any] = {}
    for name, stream in (("out", process.stdout), ("err", process.stderr)):
        if stream is None:
            continue
        try:
            os.set_blocking(stream.fileno(), False)
            streams[name] = stream
        except (OSError, ValueError):
            pass
    selector = selectors.DefaultSelector()
    for name, stream in streams.items():
        selector.register(stream, selectors.EVENT_READ, name)
    try:
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            events = selector.select(timeout=min(remaining, 0.05))
            for key, _ in events:
                stream = streams[key.data]
                try:
                    chunk = os.read(stream.fileno(), 65536)
                except (BlockingIOError, OSError):
                    continue
                if chunk:
                    collected[key.data].extend(chunk)
                else:  # EOF on this pipe
                    selector.unregister(stream)
    finally:
        selector.close()
        for stream in streams.values():
            try:
                stream.close()
            except OSError:
                pass
    return bytes(collected["out"]), bytes(collected["err"])


def _mono_ns() -> int:
    return time.monotonic_ns()


def _kill_group(process: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(os.getpgid(process.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        process.kill()


def _split_batch_stderr(
    stderr: str, command_count: int
) -> tuple[str, tuple[int, ...] | None]:
    codes: dict[int, int] = {}
    kept: list[str] = []
    for line in stderr.splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith(_BATCH_MARKER) and "=" in stripped:
            try:
                index, code = stripped[len(_BATCH_MARKER) :].split("=", 1)
                codes[int(index)] = int(code)
                continue
            except ValueError:
                pass
        kept.append(line)
    if len(codes) != command_count:
        return "".join(kept), None
    return "".join(kept), tuple(codes[i] for i in range(command_count))


def execute(
    backend: ExecutionBackend,
    command: Sequence[str] | str,
    *,
    cwd: str,
    timeout_seconds: float,
    env: Mapping[str, str] | None = None,
    input_text: str | None = None,
    bash_env: str | None = None,
    marks: dict[str, tuple[int, int]] | None = None,
) -> ExecOutcome:
    """Run ``command`` under ``backend`` preserving semantics."""
    start = _mono_ns()
    argv = build_argv(backend, command)
    if marks is not None:
        marks["argv_build"] = (start, _mono_ns())
    child_env = _child_env(backend, env, bash_env)
    if backend is ExecutionBackend.BASH_CLEAN:
        # env -i guarantees nothing leaks even if caller env is None
        controlled = dict(child_env or {})
        argv = (
            ["env", "-i"]
            + [f"{key}={value}" for key, value in sorted(controlled.items())]
            + list(argv)
        )
        child_env = {}
    returncode, stdout_b, stderr_b, timed_out = _run_argv(
        argv,
        cwd=cwd,
        timeout_seconds=timeout_seconds,
        env=child_env,
        input_text=input_text,
        marks=marks,
    )
    start = _mono_ns()
    stdout = stdout_b.decode("utf-8", errors="replace")
    stderr = stderr_b.decode("utf-8", errors="replace")
    if marks is not None:
        marks["output_capture"] = (start, _mono_ns())
    exit_codes: tuple[int, ...] | None = None
    if backend is ExecutionBackend.BATCH:
        assert isinstance(command, (list, tuple))
        stderr, exit_codes = _split_batch_stderr(stderr, len(command))
        if exit_codes is not None and not timed_out:
            returncode = max(exit_codes)
    return ExecOutcome(
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
        timed_out=timed_out,
        exit_codes=exit_codes,
    )