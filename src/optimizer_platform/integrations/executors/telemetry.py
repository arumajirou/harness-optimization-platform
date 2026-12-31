"""Structured run telemetry for adaptive-executor consumer integrations.

One JSONL record per execution event.  Design rules (mission §3):

- unique ``run_id`` (per process), ``session_id``, ``task_id`` and
  ``correlation_id`` tie records across processes and consumers
- command start/end epochs, exit codes, elapsed time, phase durations
  (queue/approval/startup/execution/cleanup), MCP timings and discrete
  events (timeout/retry/stall/duplicate)
- OpenTelemetry-compatible correlation: W3C ``trace_id``/``span_id``
  (32/16 lowercase hex) are emitted so an OTel collector can join spans;
  no OTel SDK dependency is required
- GPU utilisation is *observed* (nvidia-smi probe, best-effort, no
  inference requests) and stored as a number or null
- secrets/prompts/env/raw output are never persisted: commands are
  stored as SHA-256 prefixes only; sizes and timings instead of content
- file permissions 0600 explicitly at creation (WSL mounts ignore
  mkdir/popen modes), single-generation rotation at ``max_bytes``,
  bounded tail reads
- cross-process append safety via ``fcntl.flock`` on POSIX
- persistence failures are counted and surfaced once per process
  (never silent), but never break the execution path
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_PATH = Path.home() / ".local/state/adaptive-executor/telemetry.jsonl"
ENV_PATH = "ADAPTIVE_EXECUTOR_TELEMETRY"
RUN_ID = uuid.uuid4().hex
_WARNED = threading.Event()
_failure_count = 0
_failure_lock = threading.Lock()

try:
    import fcntl

    _HAVE_FLOCK = True
except ImportError:  # pragma: no cover - non-POSIX
    _HAVE_FLOCK = False


@dataclass(frozen=True)
class TelemetryRecord:
    correlation_id: str
    consumer: str
    backend: str
    wall_ms: float
    success: bool
    output_bytes: int
    segments_ms: dict[str, float] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)
    # --- mission §3 extensions (all optional, additive) ---
    run_id: str = RUN_ID
    session_id: str | None = None
    task_id: str | None = None
    command_sha256: str | None = None
    exit_code: int | None = None
    started_at: float | None = None
    ended_at: float | None = None
    event: str = "execution"  # execution | timeout | retry | stall | duplicate | init | request | response | cancel
    trace_id: str | None = None
    span_id: str | None = None
    gpu_util_pct: float | None = None
    cpu_user_ms: float | None = None
    cpu_sys_ms: float | None = None
    rss_kb: int | None = None


def command_fingerprint(command: object) -> str | None:
    """SHA-256 prefix of the canonical command form — never the command."""
    try:
        blob = json.dumps(command, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        blob = repr(command)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def new_trace_ids() -> tuple[str, str]:
    """W3C trace context pair (32/16 hex) for OTel-compatible joining."""
    return uuid.uuid4().hex, uuid.uuid4().hex[:16]


def _observe_gpu() -> float | None:
    """Best-effort GPU utilisation probe; NEVER submits work to the GPU."""
    try:
        import subprocess

        completed = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=utilization.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        if completed.returncode != 0:
            return None
        first = completed.stdout.strip().splitlines()[0]
        return float(first.split(",")[0])
    except Exception:  # noqa: BLE001 - observation must never break emission
        return None


class TelemetrySink:
    def __init__(
        self,
        path: str | os.PathLike[str] | None = None,
        *,
        max_bytes: int = 10 * 1024 * 1024,
        observe_gpu: bool = False,
    ) -> None:
        raw = path or os.environ.get(ENV_PATH) or DEFAULT_PATH
        self.path = Path(raw)
        self.max_bytes = max_bytes
        self.observe_gpu = observe_gpu
        self._lock = threading.Lock()
        self.failed_count = 0

    # -- public API ---------------------------------------------------------
    def emit(self, record: TelemetryRecord) -> bool:
        global _failure_count
        try:
            data = asdict(record)
            if self.observe_gpu and data.get("gpu_util_pct") is None:
                data["gpu_util_pct"] = _observe_gpu()
            line = json.dumps(data, ensure_ascii=False, sort_keys=True) + "\n"
            with self._lock:
                self._rotate_if_needed()
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as handle:
                    try:
                        os.fchmod(handle.fileno(), 0o600)
                    except (OSError, AttributeError):
                        pass  # best-effort on exotic filesystems
                    if _HAVE_FLOCK:
                        try:
                            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                        except OSError:
                            pass
                    handle.write(line)
                    handle.flush()
                    if _HAVE_FLOCK:
                        try:
                            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                        except OSError:
                            pass
            return True
        except OSError:
            with _failure_lock:
                self.failed_count += 1
                _failure_count += 1
            if not _WARNED.is_set():
                _WARNED.set()
                print(
                    f"telemetry: persistence failed for {self.path} "
                    "(records dropped, execution continues)",
                    file=sys.stderr,
                )
            return False

    @property
    def process_failure_count(self) -> int:
        with _failure_lock:
            return _failure_count

    def read_recent(self, limit: int = 50) -> list[dict[str, Any]]:
        """Bounded tail read: seeks from the end, never loads the whole file."""
        if not self.path.exists():
            return []
        chunk = 64 * 1024
        collected: list[str] = []
        with self.path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            position = handle.tell()
            while position > 0 and len(collected) < limit + 1:
                read_size = min(chunk, position)
                position -= read_size
                handle.seek(position)
                collected.append(handle.read(read_size).decode("utf-8", errors="replace"))
        text = "".join(reversed(collected))
        lines = text.splitlines()
        # the first (possibly partial) line is discarded unless the file fits
        if position > 0 and len(lines) > 1:
            lines = lines[1:]
        records = []
        for line in lines[-limit:]:
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return records

    # -- rotation ------------------------------------------------------------
    def _rotate_if_needed(self) -> None:
        try:
            if self.path.exists() and self.path.stat().st_size >= self.max_bytes:
                self.path.replace(self.path.with_suffix(self.path.suffix + ".1"))
        except OSError:
            pass  # rotation failure must not block emission