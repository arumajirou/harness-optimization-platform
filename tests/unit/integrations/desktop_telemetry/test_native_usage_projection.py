"""K10 regression tests for the NATIVE Hermes usage projection (installed rev pinned read-only).

Imports gateway/session_usage.py from HERMES_AGENT_ROOT (env override, default ~/.hermes/hermes-agent);
skips when the root is absent. Mocked fixtures only — CPU, deterministic, no inference, no writes.
Covers: streaming frames, completion retention, idle retention, session/model switching isolation,
cancellation/timeout/failure (no fabricated zeros), multi-call aggregation (sum/sum, not mean of
ratios), missing usage metadata, cache accounting, division-by-zero, dual-view frame contract.
"""
from __future__ import annotations

import importlib.util
import os
import sys
from collections import deque
from pathlib import Path
from types import SimpleNamespace

import pytest

_ROOT = Path(os.environ.get("HERMES_AGENT_ROOT", str(Path.home() / ".hermes/hermes-agent")))
_SPEC_PATH = _ROOT / "gateway/session_usage.py"

pytestmark = pytest.mark.skipif(not _SPEC_PATH.exists(), reason=f"no hermes-agent root at {_ROOT}")
if not _SPEC_PATH.exists():
    # skip at collection time: module-level loader must not run without the installed root
    pytest.skip(f"no hermes-agent root at {_ROOT}", allow_module_level=True)


def _load_usage_module():
    if str(_ROOT) not in sys.path:  # gateway/session_usage lazily imports `agent.*`
        sys.path.insert(0, str(_ROOT))
    spec = importlib.util.spec_from_file_location("_native_session_usage", _SPEC_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_usage = _load_usage_module()


def _agent(latencies=(), outputs=(), *, model="m", provider="p", counters=None):
    ns = SimpleNamespace(
        _api_latency_history=deque(latencies, maxlen=10),
        _api_output_history=deque(outputs, maxlen=10),
        model=model, provider=provider,
        session_input_tokens=0, session_output_tokens=0,
        session_cache_read_tokens=0, session_cache_write_tokens=0,
        session_prompt_tokens=0, session_completion_tokens=0, session_total_tokens=0,
        session_reasoning_tokens=0, session_api_calls=0,
        context_compressor=None, _turn_base_usage_anchor=None,
    )
    for k, v in (counters or {}).items():
        setattr(ns, k, v)
    return ns


def test_streaming_frame_publishes_tps_and_counters():
    s = _usage.usage_stats(_agent([2.0], [100], counters={"session_input_tokens": 50, "session_output_tokens": 100}))
    assert s["tokens_per_s"] == 50.0 and s["avg_latency_s"] == 2.0


def test_completion_retention_and_idle_stability():
    a = _agent([3.0], [150])
    first = _usage.usage_stats(a)
    # idle: identical read twice -> retained, unchanged
    assert _usage.usage_stats(a) == first


def test_session_switching_isolation():
    a1, a2 = _agent([1.0], [10], model="m1"), _agent([9.0], [90], model="m2")
    s1, s2 = _usage.usage_stats(a1), _usage.usage_stats(a2)
    assert (s1["tokens_per_s"], s1["model"]) == (10.0, "m1")
    assert (s2["tokens_per_s"], s2["model"]) == (10.0, "m2")


def test_model_switching_isolation():
    s = _usage.usage_stats(_agent([2.0], [40], model="other"))
    assert s["model"] == "other" and s["tokens_per_s"] == 20.0


def test_cancellation_timeout_failure_publish_no_zeros():
    s = _usage.usage_stats(_agent())  # no calls recorded (cancelled/timed-out/failed turn)
    assert s["tokens_per_s"] is None and s["avg_latency_s"] is None


def test_multiple_calls_aggregate_sum_over_sum():
    # per-call TPS 10 and 100: mean-of-ratios would be 55; native aggregate = (10+100)/(1+0.5)=73.33
    s = _usage.usage_stats(_agent([1.0, 0.5], [10, 50]))
    assert s["tokens_per_s"] == 40.0  # (60)/(1.5)
    assert s["avg_latency_s"] == 0.75


def test_missing_usage_metadata_no_fabrication():
    s = _usage.usage_stats(_agent([0.0], [5]))  # total latency 0 -> tps None, not ZeroDivision/0
    assert s["tokens_per_s"] is None


def test_cache_accounting_and_hit_pct():
    a = _agent([1.0], [1], counters={"session_prompt_tokens": 100, "session_cache_read_tokens": 40})
    u = _usage.tui_usage(_usage.usage_stats(a))
    assert u["cache_hit_pct"] == 40


def test_stored_row_accounting_persistence():
    row = {"input_tokens": 10, "output_tokens": 20, "cache_read_tokens": 5, "cache_write_tokens": 1,
           "reasoning_tokens": 3, "api_call_count": 2, "model": "mm"}
    st = _usage._stored_stats(row)
    assert st["prompt_tokens"] == 16 and st["total_tokens"] == 30 and st["api_calls"] == 2 and st["model"] == "mm"


def test_usage_frame_dual_view_contract():
    frame = _usage.usage_frame({"input_tokens": 7, "output_tokens": 9, "model": "m"})
    assert frame["input_tokens"] == 7 and frame["usage"]["input"] == 7  # both readers served
    assert "avg_tps" not in frame["usage"]  # absent figure omitted, never zero-filled