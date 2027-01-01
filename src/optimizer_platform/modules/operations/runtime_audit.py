"""Runtime audit & evidence collector (runtime hardening Task 8, ADR-RH-005).

Append-only JSONL events with secret redaction; write failures are counted,
never raised into the lifecycle path (fail-open for control flow, visible in
status). Provenance sidecars bind SHA256 + verification command. RT08 adds
spec §5 metrics (no duplicate monitoring stack: port-shaped registry only) and
a corrupt-on-read journal that fails closed while preserving evidence
(spec test 20).

J-04 explicit policy (ADR-RH-005 addendum): authorization never consults the
auditor, so an audit write failure cannot authorize an unauthorized lifecycle
operation. Evidence gaps must still never be silently tolerated: write
failures on CRITICAL_LIFECYCLE_KINDS (stop/switch/recover/quarantine/release,
domain events, and any ``*_denied`` security event) are recorded as bounded
in-memory escalations (``gaps_snapshot()``) and surfaced through CLI lifecycle
and audit output. Control flow remains fail-open; monitoring of
write_failures/critical_gaps is mandatory (docs/operations/RUNBOOK.md).
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any

_SECRET = re.compile(r"password|token|secret|api_key", re.IGNORECASE)

#: J-04: lifecycle kinds whose audit write failure must escalate (never silent).
CRITICAL_LIFECYCLE_KINDS = frozenset(
    {
        "stop_model",
        "switch_model",
        "recover",
        "ModelStopRequested",
        "ModelStartRequested",
        "RecoveryBlocked",
    }
)

_CRITICAL_GAP_BOUND = 128


def _is_critical(kind: str) -> bool:
    return kind in CRITICAL_LIFECYCLE_KINDS or kind.endswith("_denied")

SPEC_METRICS = frozenset(
    {
        "llm_worker_state",
        "llm_worker_restart_total",
        "llm_router_restart_total",
        "llm_gpu_lease_owner",
        "llm_gpu_lease_conflict_total",
        "llm_gpu_lease_stale_total",
        "llm_model_load_duration_seconds",
        "llm_model_ready_total",
        "llm_inflight_requests",
        "llm_request_cancel_total",
        "llm_request_timeout_total",
        "llm_worker_gpu_memory_bytes",
        "llm_reconciliation_mismatch_total",
    }
)


class RuntimeMetrics:
    """In-memory metric registry shaped for a future Prometheus adapter."""

    def __init__(self) -> None:
        self._counters: dict[str, float] = {}
        self._gauges: dict[str, float] = {}

    def inc(self, name: str, value: float = 1.0) -> None:
        if name not in SPEC_METRICS:
            raise ValueError(f"metric {name} is not a spec metric")
        self._counters[name] = self._counters.get(name, 0.0) + value

    def set_gauge(self, name: str, value: float) -> None:
        if name not in SPEC_METRICS:
            raise ValueError(f"metric {name} is not a spec metric")
        self._gauges[name] = value

    def snapshot(self) -> dict:
        return {"counters": dict(self._counters), "gauges": dict(self._gauges)}


class JournalCorruption(Exception):
    def __init__(self, path: Path, line_no: int, reason: str) -> None:
        super().__init__(f"corrupt audit journal {path} at line {line_no}: {reason}")
        self.path = path
        self.line_no = line_no
        self.reason = reason


class AuditJournal:
    """Append-only structured event journal; reads fail closed on corruption."""

    def __init__(self, path: str | Path, clock=None) -> None:
        self.path = Path(path)
        self._clock = clock or time.time
        self.write_failures = 0
        self._critical_gaps: deque = deque(maxlen=_CRITICAL_GAP_BOUND)
        self._critical_gaps_total = 0
        self._lock = threading.Lock()

    def append(
        self,
        kind: str,
        *,
        model_id: str | None = None,
        correlation_id: str | None = None,
        causation_id: str | None = None,
        **fields: Any,
    ) -> dict:
        event: dict[str, Any] = {
            "event_id": uuid.uuid4().hex,
            "ts": self._clock(),
            "kind": kind,
            "model_id": model_id,
            "correlation_id": correlation_id or uuid.uuid4().hex,
            "causation_id": causation_id,
        }
        for key, value in fields.items():
            event[key] = "REDACTED" if _SECRET.search(key) else value
        line = json.dumps(event, ensure_ascii=False, sort_keys=True)
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            except OSError as exc:
                self.write_failures += 1
                if _is_critical(kind):
                    self._critical_gaps_total += 1
                    self._critical_gaps.append(
                        {
                            "ts": event["ts"],
                            "kind": kind,
                            "model_id": model_id,
                            "error": str(exc),
                        }
                    )
        return event

    def gaps_snapshot(self) -> dict:
        """J-04: write_failures + bounded critical-kind escalations."""
        return {
            "write_failures": self.write_failures,
            "critical_gaps_total": self._critical_gaps_total,
            "critical_gaps": [dict(gap) for gap in self._critical_gaps],
        }

    def load(self) -> list[dict]:
        if not self.path.exists():
            return []
        events: list[dict] = []
        for line_no, line in enumerate(self.path.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError as exc:
                raise JournalCorruption(self.path, line_no, f"invalid JSON: {exc.msg}") from exc
            if not isinstance(event, dict) or not event.get("event_id") or not event.get("kind"):
                raise JournalCorruption(self.path, line_no, "missing event_id/kind")
            events.append(event)
        return events


class RuntimeAuditor:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.write_failures = 0
        self._critical_gaps: deque = deque(maxlen=_CRITICAL_GAP_BOUND)
        self._critical_gaps_total = 0
        self._lock = threading.Lock()

    def emit(
        self,
        kind: str,
        *,
        model: str | None = None,
        owner: str | None = None,
        epoch: int | None = None,
        sha256: str | None = None,
        result: str = "ok",
        correlation_id: str | None = None,
        causation_id: str | None = None,
        **fields: Any,
    ) -> None:
        event: dict[str, Any] = {
            "ts": time.time(),
            "kind": kind,
            "model": model,
            "owner": owner,
            "epoch": epoch,
            "sha256": sha256,
            "result": result,
            "correlation_id": correlation_id,
            "causation_id": causation_id,
        }
        for key, value in fields.items():
            event[key] = "REDACTED" if _SECRET.search(key) else value
        line = json.dumps(event, ensure_ascii=False, sort_keys=True)
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            except OSError as exc:
                self.write_failures += 1
                if _is_critical(kind):
                    self._critical_gaps_total += 1
                    self._critical_gaps.append(
                        {
                            "ts": event["ts"],
                            "kind": kind,
                            "model": model,
                            "error": str(exc),
                        }
                    )

    def gaps_snapshot(self) -> dict:
        """J-04: write_failures + bounded critical-kind escalations."""
        return {
            "write_failures": self.write_failures,
            "critical_gaps_total": self._critical_gaps_total,
            "critical_gaps": [dict(gap) for gap in self._critical_gaps],
        }

    def events(self) -> list[dict]:
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                out.append(json.loads(line))
        return out


class ProvenanceSidecar:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def write(self, model_sha: str, verify_command: str) -> Path:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {"sha256": model_sha, "verify_command": verify_command},
            ensure_ascii=False,
            sort_keys=True,
        )
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp, self.path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
        return self.path
