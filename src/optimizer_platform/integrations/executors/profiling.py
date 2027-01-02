"""Latency profiling for adaptive execution (mission §4E).

Monotonic clocks only, one correlation ID per run, per-segment P50/P95,
failure rate, throughput and child-process resource usage.  Records carry
sizes and timings — never raw output content, so secrets cannot leak
through profiling artifacts.  Bytes are reported as bytes; nothing here
converts bytes to tokens.

Segments measured at this layer: ``argv_build`` (tool dispatch),
``process_create``, ``command_exec`` (includes child completion and any
shell initialization inside the child), ``output_capture``.  Approval
waits, MCP transport and LLM inference waits belong to the consumer
harness and are recorded there; this module does not invent them.
"""
from __future__ import annotations

import resource
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from optimizer_platform.integrations.executors.backends import (
    ExecOutcome,
    ExecutionBackend,
    execute,
)


@dataclass(frozen=True)
class ProfileRecord:
    correlation_id: str
    backend: str
    segments: Mapping[str, tuple[int, int]]  # name -> (start_ns, end_ns)
    output_bytes: int
    child_rss_bytes: int
    child_cpu_seconds: float
    success: bool

    def segment_ms(self, name: str) -> float:
        start, end = self.segments[name]
        return (end - start) / 1_000_000


@dataclass
class LatencyRecorder:
    records: list[ProfileRecord] = field(default_factory=list)

    def add(self, record: ProfileRecord) -> None:
        self.records.append(record)


@dataclass
class LatencySummary:
    _samples: dict[str, list[float]] = field(default_factory=dict)
    _count: int = 0
    _failures: int = 0
    _first_at: float | None = None
    _last_at: float | None = None

    def observe(self, segment: str, duration_ms: float, *, success: bool) -> None:
        now = time.monotonic()
        if self._first_at is None:
            self._first_at = now
        self._last_at = now
        self._samples.setdefault(segment, []).append(duration_ms)
        self._count += 1
        if not success:
            self._failures += 1

    @property
    def count(self) -> int:
        return self._count

    @property
    def failure_rate(self) -> float:
        return self._failures / self._count if self._count else 0.0

    @property
    def throughput_per_second(self) -> float:
        if self._first_at is None or self._last_at is None:
            return 0.0
        elapsed = self._last_at - self._first_at
        if elapsed <= 0:
            return float(self._count)
        return self._count / elapsed

    def percentile(self, segment: str, q: float) -> float:
        samples = sorted(self._samples.get(segment, []))
        if not samples:
            return 0.0
        if len(samples) == 1:
            return samples[0]
        index = (q / 100.0) * (len(samples) - 1)
        lower = int(index)
        upper = min(lower + 1, len(samples) - 1)
        weight = index - lower
        return samples[lower] * (1 - weight) + samples[upper] * weight

    def summarize(self) -> dict[str, dict[str, float]]:
        return {
            segment: {
                "count": float(len(samples)),
                "p50_ms": self.percentile(segment, 50),
                "p95_ms": self.percentile(segment, 95),
            }
            for segment, samples in sorted(self._samples.items())
        }


def _child_usage() -> tuple[int, float]:
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_maxrss * 1024, usage.ru_utime + usage.ru_stime


def execute_traced(
    backend: ExecutionBackend,
    command: Sequence[str] | str,
    *,
    cwd: str,
    timeout_seconds: float,
    recorder: LatencyRecorder | None = None,
    **kwargs: object,
) -> ExecOutcome:
    """Run like :func:`backends.execute`; when ``recorder`` is given, also
    record a monotonic profile with a fresh correlation ID."""
    if recorder is None:
        return execute(
            backend, command, cwd=cwd, timeout_seconds=timeout_seconds, **kwargs  # type: ignore[arg-type]
        )
    correlation_id = uuid.uuid4().hex
    marks: dict[str, tuple[int, int]] = {}
    rss_before, cpu_before = _child_usage()
    outcome = execute(
        backend,
        command,
        cwd=cwd,
        timeout_seconds=timeout_seconds,
        marks=marks,
        **kwargs,  # type: ignore[arg-type]
    )
    rss_after, cpu_after = _child_usage()
    recorder.add(
        ProfileRecord(
            correlation_id=correlation_id,
            backend=backend.value,
            segments=dict(marks),
            output_bytes=len(outcome.stdout.encode("utf-8"))
            + len(outcome.stderr.encode("utf-8")),
            child_rss_bytes=max(0, rss_after - rss_before),
            child_cpu_seconds=max(0.0, cpu_after - cpu_before),
            success=outcome.succeeded,
        )
    )
    return outcome