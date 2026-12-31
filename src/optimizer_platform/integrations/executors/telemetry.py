"""Shared telemetry sink for adaptive-executor consumer integrations.

Every consumer path (MCP server, Hermes terminal provider, future plugin
wrappers) appends one JSONL record per execution with a correlation ID,
so an external auditor can tie a tool call in any agent to the executor
telemetry.  The sink is best-effort: telemetry failure never breaks the
execution path.  Records carry sizes and timings — never raw output.
"""
from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_PATH = Path.home() / ".local/state/adaptive-executor/telemetry.jsonl"
ENV_PATH = "ADAPTIVE_EXECUTOR_TELEMETRY"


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


class TelemetrySink:
    def __init__(self, path: str | os.PathLike[str] | None = None) -> None:
        raw = path or os.environ.get(ENV_PATH) or DEFAULT_PATH
        self.path = Path(raw)
        self._lock = threading.Lock()

    def emit(self, record: TelemetryRecord) -> bool:
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(asdict(record), ensure_ascii=False) + "\n")
            return True
        except OSError:
            return False

    def read_recent(self, limit: int = 50) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        lines = self.path.read_text(encoding="utf-8").splitlines()[-limit:]
        records = []
        for line in lines:
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return records