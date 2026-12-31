"""Before/after latency measurement for the MCP fix cycle (CPU-only).

Cycle 2026-12-31f corrections (R07/R08):
- cold start is measured with a FRESH subprocess per sample (previous
  loop re-initialized a warm server and mislabeled it "init latency")
- cleanup is measured with a FRESH subprocess per sample (previous loop
  terminated the same dead process repeatedly → meaningless 0.006 ms)
- cold startup, warm request latency, tool execution, timeout detection
  and cleanup are reported as SEPARATE numbers

BEFORE (evidence, historical):
- field incident: blocked in anon_pipe_read > 373 s (GPU 0%, VRAM held)
- isolated reproduction: outer `timeout 40` → rc=124 (unbounded read)

GPU/agent-E2E attributions are explicitly NOT claimed.
"""
from __future__ import annotations

import json
import statistics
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

COLD_SAMPLES = 7
WARM_SAMPLES = 10


def _pct(values, q):
    ordered = sorted(values)
    idx = min(len(ordered) - 1, int(q / 100 * len(ordered)))
    return round(ordered[idx], 3)


def main() -> int:
    evidence = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(".")
    evidence.mkdir(parents=True, exist_ok=True)
    tel = evidence / "perf-telemetry.jsonl"

    # --- cold start: fresh process → initialize response ---
    cold_init = []
    for i in range(COLD_SAMPLES):
        proc = _spawn(tel)
        try:
            t0 = time.monotonic()
            _request(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                            "params": {"protocolVersion": "2024-11-05"}})
            cold_init.append((time.monotonic() - t0) * 1000)
        finally:
            _terminate(proc)

    # --- warm server: request latency, tool e2e, notify non-stall ---
    proc = _spawn(tel)
    warm_req, tool_times = [], []
    try:
        _request(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        for i in range(WARM_SAMPLES):
            t0 = time.monotonic()
            _request(proc, {"jsonrpc": "2.0", "id": 10 + i, "method": "tools/list"})
            warm_req.append((time.monotonic() - t0) * 1000)
        for i in range(WARM_SAMPLES):
            t0 = time.monotonic()
            _request(proc, {
                "jsonrpc": "2.0", "id": 100 + i, "method": "tools/call",
                "params": {"name": "adaptive_execute", "arguments": {
                    "command": [sys.executable, "-c", f"print('lat-{i}')"],
                    "cwd": str(evidence)}},
            })
            tool_times.append((time.monotonic() - t0) * 1000)
        t0 = time.monotonic()
        _notify(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        _request(proc, {"jsonrpc": "2.0", "id": 200, "method": "tools/list"})
        notify_then_request_ms = (time.monotonic() - t0) * 1000
    finally:
        _terminate(proc)

    # --- cleanup: FRESH healthy server per sample (R07) ---
    cleanup_times = []
    for _ in range(5):
        fresh = _spawn(tel)
        _request(fresh, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        t0 = time.monotonic()
        _terminate(fresh)
        cleanup_times.append((time.monotonic() - t0) * 1000)

    # --- timeout detection: fresh slow server per sample ---
    detection = []
    for _ in range(5):
        slow = _spawn(tel, server_args=[sys.executable, "-c", _FAKE_ECHO_SERVER])
        try:
            t0 = time.monotonic()
            try:
                _request(slow, {"jsonrpc": "2.0", "id": 1, "method": "slow"},
                         timeout=0.3)
            except McpTestTimeout:
                detection.append((time.monotonic() - t0) * 1000)
        finally:
            _terminate(slow)

    report = {
        "before": {
            "field_stall_seconds_observed": 373,
            "reproduction": "outer timeout 40s rc=124 (unbounded readline on notification)",
            "agent_wait": "unbounded (deadlock)",
        },
        "after": {
            "cold_start_init_ms": {
                "p50": _pct(cold_init, 50), "p95": _pct(cold_init, 95),
                "samples": len(cold_init), "note": "fresh subprocess per sample (R08 fix)",
            },
            "warm_request_ms": {
                "p50": _pct(warm_req, 50), "p95": _pct(warm_req, 95),
                "samples": len(warm_req),
            },
            "tool_execution_e2e_ms": {
                "p50": _pct(tool_times, 50), "p95": _pct(tool_times, 95),
                "samples": len(tool_times),
            },
            "notify_then_request_ms": round(notify_then_request_ms, 3),
            "timeout_detection_ms": {
                "p50": _pct(detection, 50), "deadline": 300.0,
                "samples": len(detection),
            },
            "cleanup_ms": {
                "p50": _pct(cleanup_times, 50), "budget": 5000.0,
                "note": "fresh healthy server per sample (R07 fix)",
                "samples": len(cleanup_times),
            },
            "mean_warm_ms": round(statistics.fmean(warm_req), 3),
        },
        "not_claimed": ["GPU idle attribution", "agent E2E (requires separate window)"],
    }
    out = evidence / "mcp-fix-perf-v2.json"
    out.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())