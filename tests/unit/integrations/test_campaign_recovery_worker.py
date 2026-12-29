"""Worker orchestration tests: RED-first negative tests for R03/R04/R07/R08.

Imports scripts/campaign_worker.py as a module; all I/O seams are injectable.
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]


def _load_worker():
    spec = importlib.util.spec_from_file_location(
        "campaign_worker_under_test", REPO / "scripts" / "campaign_worker.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


worker = _load_worker()


# ------------------------------------------------------------ R08 restoration

def test_restore_failure_stays_visible_and_does_not_disarm(tmp_path):
    snap = {"initial_model_ids": ["m-original"], "configs": {}}
    calls = {"n": 0}

    def failing_post(url, body, timeout):
        calls["n"] += 1
        raise OSError("service unreachable")

    result = worker.restore_initial(
        snap, tmp_path,
        http_post=failing_post,
        router_running=lambda: [],
        gpu_busy=lambda: [],
        sleep=lambda _s: None)
    assert result["ok"] is False
    assert (tmp_path / "DISARM_WATCHDOG").exists() is False
    saved = json.loads((tmp_path / "RESTORE_VERIFICATION.json").read_text())
    assert saved["ok"] is False


def test_restore_uses_snapshot_model_not_hardcoded_fallback(tmp_path):
    seen = {}
    snap = {"initial_model_ids": ["m-actual-original"], "configs": {}}

    def ok_post(url, body, timeout):
        seen["model"] = body.get("model")
        return {"choices": [{"message": {"content": "42"}}]}

    result = worker.restore_initial(
        snap, tmp_path,
        http_post=ok_post,
        router_running=lambda: [{"model": "m-actual-original", "state": "ready"}],
        gpu_busy=lambda: [],
        sleep=lambda _s: None)
    assert result["ok"] is True
    assert seen["model"] == "m-actual-original"
    assert (tmp_path / "DISARM_WATCHDOG").exists() is True  # disarmed only after success


def test_restore_without_recorded_model_fails_loudly(tmp_path):
    snap = {"initial_model_ids": [], "configs": {}}
    result = worker.restore_initial(
        snap, tmp_path,
        http_post=lambda *a, **k: pytest.fail("must not call"),
        router_running=lambda: [],
        gpu_busy=lambda: [],
        sleep=lambda _s: None)
    assert result["ok"] is False
    assert "no initial model" in (result.get("error") or "").lower()
    assert (tmp_path / "DISARM_WATCHDOG").exists() is False


# ------------------------------------------------------------ R07 independent watchdog

def test_watchdog_script_verifies_identity_not_port(tmp_path):
    path = worker.write_recovery_watchdog(tmp_path, worker_pid=4242)
    text = Path(path).read_text()
    assert "starttime" in text
    assert "identity" in text.lower() or "cmdline" in text
    # must not kill purely by port: the port lookup may only feed an identity check
    assert "watchdog_identity" in text or "identity_matches" in text


def test_watchdog_runs_as_separately_supervised_service(tmp_path):
    cmd = worker.build_watchdog_command(tmp_path / "watchdog.py", unit_suffix="test123")
    assert cmd[0].endswith("systemd-run")
    assert "--user" in cmd
    assert any("watchdog.py" in c for c in cmd)


# ------------------------------------------------------------ duplicate worker

def test_duplicate_worker_refuses_second_instance(tmp_path):
    lock1 = worker.acquire_worker_lock(tmp_path)
    assert lock1 is not None
    lock2 = worker.acquire_worker_lock(tmp_path)
    assert lock2 is None
    lock1.close()
    lock3 = worker.acquire_worker_lock(tmp_path)
    assert lock3 is not None
    lock3.close()


# ------------------------------------------------------------ active inference guard

def test_quiescent_refuses_when_requests_active():
    state = {"n": [{"time": 1.0}, {"time": 2.0}]}

    def getter(url, timeout):
        return {"live": {"state": "idle"}, "requests": list(state["n"])}

    # stable: no new requests between the two samples
    assert worker.quiescent(19199, metrics_getter=getter, sleep=lambda _s: None) is True

    # a request arrives during the observation window -> refuse to stop
    def grow(_s):
        state["n"].append({"time": 3.0})

    assert worker.quiescent(19199, metrics_getter=getter, sleep=grow) is False

    # engine busy -> refuse even when counts are stable
    def busy(url, timeout):
        return {"live": {"state": "busy"}, "requests": []}

    assert worker.quiescent(19199, metrics_getter=busy, sleep=lambda _s: None) is False


# ------------------------------------------------------------ R04 bounded GPU wait

def test_gpu_wait_never_exceeds_two_retries(tmp_path):
    # decision logic lives in the domain; the worker must consult it per config
    from optimizer_platform.modules.benchmarks import campaign as c
    assert c.gpu_wait_action(retries_used=0, remaining_s=600.0, deadline_remaining_s=3600.0) == "WAIT"
    assert c.gpu_wait_action(retries_used=2, remaining_s=600.0, deadline_remaining_s=3600.0) == "ABORT"