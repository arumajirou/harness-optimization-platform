"""Before/after latency measurement for the MCP deadlock fix (CPU-only).

BEFORE (evidence, not re-measured destructively):
- field incident: pytest + child blocked in anon_pipe_read > 373 s
  (OpenCode PID 2781484 waiting; GPU 0% util, VRAM allocated)
- isolated reproduction 2026-12-31: outer `timeout 40` killed pytest,
  rc=124 — the notification readline had no deadline (unbounded)

AFTER (measured here): every latency is bounded by construction.
GPU/agent-E2E attributions are explicitly NOT claimed.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "tests/unit/integrations/executors"))

from test_mcp_server import (
    _FAKE_ECHO_SERVER,
    McpTestTimeout,
    _notify,
    _request,
    _spawn,
    _terminate,
)

SAMPLES = 10


def main() -> int:
    evidence = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(".")
    evidence.mkdir(parents=True, exist_ok=True)
    tel = evidence / "perf-telemetry.jsonl"

    # init latency
    proc = _spawn(tel)
    init_times = []
    try:
        for _ in range(SAMPLES):
            # re-init on the same server is allowed (idempotent handshake)
            t0 = time.monotonic()
            _request(proc, {"jsonrpc": "2.0", "id": len(init_times) + 1,
                            "method": "initialize", "params": {}})
            init_times.append((time.monotonic() - t0) * 1000)
        # tool response latency (e2e incl. command execution)
        tool_times = []
        for i in range(SAMPLES):
            t0 = time.monotonic()
            _request(proc, {
                "jsonrpc": "2.0", "id": 100 + i, "method": "tools/call",
                "params": {"name": "adaptive_execute", "arguments": {
                    "command": [sys.executable, "-c", f"print('lat-{i}')"],
                    "cwd": str(evidence)}},
            })
            tool_times.append((time.monotonic() - t0) * 1000)
        # notification must not stall: bounded absence + next request ok
        t0 = time.monotonic()
        _notify(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        _request(proc, {"jsonrpc": "2.0", "id": 200, "method": "tools/list"})
        notify_then_request_ms = (time.monotonic() - t0) * 1000
    finally:
        cleanup_times = []
        for _ in range(3):
            t0 = time.monotonic()
            _terminate(proc)
            cleanup_times.append((time.monotonic() - t0) * 1000)

    # timeout detection latency against a slow fake server
    # (fresh server per sample: a timed-out request's late response would
    #  otherwise desync the stream)
    detection = []
    for _ in range(5):
        slow_proc = _spawn(tel, server_args=[sys.executable, "-c", _FAKE_ECHO_SERVER])
        try:
            t0 = time.monotonic()
            try:
                _request(slow_proc, {"jsonrpc": "2.0", "id": 1, "method": "slow"},
                         timeout=0.3)
            except McpTestTimeout:
                detection.append((time.monotonic() - t0) * 1000)
        finally:
            _terminate(slow_proc)

    def pct(values, q):
        ordered = sorted(values)
        idx = min(len(ordered) - 1, int(q / 100 * len(ordered)))
        return round(ordered[idx], 3)

    report = {
        "before": {
            "field_stall_seconds_observed": 373,
            "reproduction": "outer timeout 40s rc=124 (unbounded readline on notification)",
            "agent_wait": "unbounded (deadlock)",
        },
        "after": {
            "init_latency_ms": {"p50": pct(init_times, 50), "p95": pct(init_times, 95), "samples": len(init_times)},
            "tool_response_e2e_ms": {"p50": pct(tool_times, 50), "p95": pct(tool_times, 95), "samples": len(tool_times)},
            "notify_then_request_ms": round(notify_then_request_ms, 3),
            "timeout_detection_ms": {"p50": pct(detection, 50), "deadline": 300.0, "samples": len(detection)},
            "child_cleanup_ms": {"p50": pct(cleanup_times, 50), "budget": 5000.0},
        },
        "not_claimed": ["GPU idle attribution", "agent E2E (requires separate window)"],
    }
    out = evidence / "mcp-deadlock-fix-perf.json"
    out.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())