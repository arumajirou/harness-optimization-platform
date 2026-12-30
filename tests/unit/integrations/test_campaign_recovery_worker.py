"""Worker orchestration tests: whole campaigns against a fake host.

Imports scripts/campaign_worker.py as a module; no live service, lease or GPU is touched.
"""

import importlib.util
import json
import sys
import threading
from dataclasses import replace
from pathlib import Path

import pytest
from recovery_fakes import FakeHost

REPO = Path(__file__).resolve().parents[3]


def _load_worker():
    spec = importlib.util.spec_from_file_location(
        "campaign_worker_under_test", REPO / "scripts" / "campaign_worker.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


worker = _load_worker()


# ------------------------------------------------------------ whole-campaign runs on a fake host


@pytest.fixture
def campaign(tmp_path, monkeypatch):
    """main() against a fake host; the fake watchdog is armed, nothing is launched."""
    host = FakeHost()
    host.load("orig-512k")
    yaml = tmp_path / "router.yaml"
    yaml.write_text("models: {}\n")
    monkeypatch.setattr(worker, "HOST", host)
    monkeypatch.setattr(worker, "STATE_ROOT", tmp_path / "state")
    monkeypatch.setattr(worker, "ROUTER_YAML", yaml)
    monkeypatch.setattr(worker, "CONFIG_FILES", {"router_yaml": yaml})
    monkeypatch.setattr(worker, "STOP", threading.Event())
    monkeypatch.setattr(worker, "REPAIRS", {"global": 0, "per_task": {}})
    monkeypatch.setattr(worker, "LOGF", None)
    monkeypatch.setattr(worker, "STATE", {})
    monkeypatch.setattr(worker.cs, "gpu_probe", lambda: {})
    monkeypatch.setattr(
        worker, "config_fingerprint", lambda e, info: {"cmd": e.config_id}
    )
    monkeypatch.setattr(worker.wd, "arm", lambda d, h, **kw: None)
    monkeypatch.setattr(worker.wd, "is_alive", lambda d, h: True)
    monkeypatch.setattr(worker, "run_config", _passing)

    class Run:
        def __init__(self):
            self.host = host

        def __call__(self, *argv):
            self.rc = worker.main(["--grace", "60", *argv])
            self.dir = Path((tmp_path / "state" / "run-latest.txt").read_text().strip())
            self.progress = json.loads((self.dir / "PROGRESS.json").read_text())
            self.attempts = worker.ev.AttemptStore(self.dir).read_all()
            return self

    return Run()


def _passing(entry, info, deadline):
    return {
        "config_id": entry.config_id,
        "family": entry.family,
        "variant": entry.variant,
        "context": entry.context,
        "status": "PASSED",
        "score": 1.0,
        "fingerprint": {"cmd": entry.config_id},
        "screening": {
            "tasks": [
                {"task": t, "passed": True, "error": None} for t in worker.SCREEN_TASKS
            ]
        },
    }


def test_model_switch_during_grace_leaves_the_other_client_alone(campaign):
    """The 2026-12-30 failure: another client loaded a different model in the grace period."""
    campaign.host.at(30, lambda: campaign.host.load("other-512k"))
    run = campaign()
    assert run.rc == 1
    assert run.host.unloads == [] and run.host.signals == [] and run.host.chats == []
    assert run.host.serving["model"] == "other-512k"
    assert (
        run.progress["phase"] == "ABORTED_SERVICE_UNTOUCHED"
        and run.progress["terminal"]
    )
    assert "MODEL_CHANGED" in run.progress["abort_reason"]
    assert run.attempts == []  # nothing ran, so nothing claims to be an attempt


def test_complete_campaign_restores_the_exact_original(campaign):
    run = campaign()
    assert run.rc == 0
    assert run.progress["phase"] == "COMPLETED"
    assert run.progress["completed"] == run.progress["total"] == 76
    assert (
        run.host.unloads == ["orig-512k"] and run.host.serving["model"] == "orig-512k"
    )
    assert run.progress["restore"]["restored"] is True
    assert len(run.attempts) == 76


def test_completed_work_with_failed_restoration_is_not_success(campaign):
    campaign.host.chat_error = "backend gone"
    run = campaign()
    assert run.rc == 3
    assert run.progress["phase"] == "COMPLETED_RESTORE_FAILED"
    assert "INFERENCE_FAILED" in run.progress["restore"]["reason"]


def test_crash_after_stop_still_restores(campaign, monkeypatch):
    monkeypatch.setattr(worker, "screening_loop", lambda *a, **k: 1 / 0)
    run = campaign()
    assert run.rc == 1
    assert run.progress["phase"] == "ABORTED_RESTORED"
    assert "ZeroDivisionError" in run.progress["abort_reason"]
    assert run.host.serving["model"] == "orig-512k"


def test_unarmed_watchdog_aborts_before_any_stop(campaign, monkeypatch):
    def refuse(d, h, **kw):
        raise worker.wd.WatchdogError("no systemd")

    monkeypatch.setattr(worker.wd, "arm", refuse)
    monkeypatch.setattr(worker.wd, "is_alive", lambda d, h: False)
    run = campaign()
    assert run.rc == 1 and run.host.unloads == []
    assert "no systemd" in run.progress["abort_reason"]
    assert (
        worker.ev.verify_evidence_dir(run.dir) == []
    )  # the worker finalizes when no watchdog can


def test_dead_watchdog_stops_the_campaign_and_restores(campaign, monkeypatch):
    calls = iter([True] + [False] * 100)
    monkeypatch.setattr(worker.wd, "is_alive", lambda d, h: next(calls))
    run = campaign()
    assert run.progress["phase"] == "ABORTED_RESTORED"
    assert "watchdog" in run.progress["abort_reason"] and run.attempts == []


def test_unverifiable_original_refuses_to_start(campaign):
    campaign.host.models["orig-512k"]["context"] = None
    run = campaign()
    assert run.rc == 1 and run.host.unloads == []
    assert "context" in run.progress["abort_reason"]


def test_worker_leaves_hashing_to_the_watchdog(campaign):
    run = campaign()
    assert not (run.dir / "SHA256SUMS").exists()


def test_foreign_gpu_process_aborts_and_the_config_stays_retryable(
    campaign, monkeypatch
):
    def contended(entry, info, deadline):
        raise worker.CampaignAbort("GPU held by foreign process(es) [7]")

    monkeypatch.setattr(worker, "run_config", contended)
    run = campaign()
    assert run.progress["phase"] == "ABORTED_RESTORED"
    assert len(run.attempts) == 1
    assert worker.c.resume_action(run.attempts[0]) == "retry"


def test_resume_reuses_matching_attempts_without_running_them(campaign, monkeypatch):
    ran = []

    def first_three(entry, info, deadline):
        ran.append(entry.config_id)
        if len(ran) == 4:
            raise worker.CampaignAbort("lease contention")
        return _passing(entry, info, deadline)

    monkeypatch.setattr(worker, "run_config", first_three)
    first = campaign()
    before = sorted((p, p.read_bytes()) for p in first.dir.rglob("attempts/*/*.json"))
    source, done = first.dir, list(ran[:3])
    ran.clear()
    ran.extend(["-"] * 4)
    campaign.host.sleep(1)
    monkeypatch.setattr(worker, "campaign_stamp", lambda: "second")
    second = campaign("--resume", str(source))
    assert second.progress["phase"] == "COMPLETED"
    assert not set(done) & set(ran) and len(ran) == 4 + 73
    reused = [a for a in second.attempts if a.get("reused_from")]
    assert sorted(a["config_id"] for a in reused) == sorted(done)
    assert all(a["reused_from"]["campaign"] == str(source) for a in reused)
    assert before == sorted(
        (p, p.read_bytes()) for p in source.rglob("attempts/*/*.json")
    )


def test_acceptance_restores_then_a_refused_second_stop_keeps_the_restored_state(
    campaign, monkeypatch
):
    enumerate_matrix = worker.c.enumerate_matrix
    monkeypatch.setattr(
        worker.c,
        "enumerate_matrix",
        lambda t: [replace(e, registered=True) for e in enumerate_matrix(t)],
    )
    monkeypatch.setattr(
        worker,
        "run_config",
        lambda e, i, d: {**_passing(e, i, d), "draft": {"drafts_offered": 5}},
    )
    restore = worker.restore_original

    def restore_then_switch():
        result = restore()
        campaign.host.load("other-512k")
        return result

    monkeypatch.setattr(worker, "restore_original", restore_then_switch)
    run = campaign("--acceptance-first")
    assert len(run.attempts) == 2 and run.host.unloads == ["orig-512k"]
    assert run.progress["phase"] == "ABORTED_RESTORED"
    assert "MODEL_CHANGED" in run.progress["abort_reason"]


def test_sigterm_during_grace_leaves_the_service_untouched(campaign):
    campaign.host.at(10, lambda: worker.STOP.set())
    run = campaign()
    assert run.progress["phase"] == "ABORTED_SERVICE_UNTOUCHED"
    assert run.host.unloads == [] and run.host.now < 60


def test_lease_script_is_hashed_from_its_real_location():
    path = worker.CONFIG_FILES["lease_script"]
    assert str(path).endswith(
        ".local/state/model-launchers/verified-contexts/with-gpu-lease.sh"
    )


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


# ------------------------------------------------------------ R04 bounded GPU wait


def test_gpu_wait_never_exceeds_two_retries(tmp_path):
    # decision logic lives in the domain; the worker must consult it per config
    from optimizer_platform.modules.benchmarks import campaign as c

    assert (
        c.gpu_wait_action(
            retries_used=0, remaining_s=600.0, deadline_remaining_s=3600.0
        )
        == "WAIT"
    )
    assert (
        c.gpu_wait_action(
            retries_used=2, remaining_s=600.0, deadline_remaining_s=3600.0
        )
        == "ABORT"
    )


def test_a_live_process_that_never_reports_healthy_is_a_launch_failure(
    campaign, monkeypatch
):
    class Alive:
        pid = 1

        def poll(self):
            return None

    class Nothing:
        def add_tree(self, host, pid):
            pass

    def refuse(*args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(worker, "owned", Nothing)
    monkeypatch.setattr(worker, "http_json", refuse)
    monkeypatch.setattr(worker.time, "sleep", lambda s: None)
    assert worker.wait_service(1, Alive(), 0.05) is False


# ------------------------------------------------------------ campaign GPU lease (R05 enforcement)


def test_worker_acquires_gpu_lease_and_releases_it(campaign):
    """Atomic acquisition before the grace period; clean release at the end."""
    run = campaign()
    assert run.rc == 0
    lease_dir = worker.STATE_ROOT / "leases"
    # Released cleanly: metadata gone, and the flock path is free again.
    assert not (lease_dir / "campaign-gpu.json").exists()
    import fcntl
    import os
    fd = os.open(str(lease_dir / "campaign-gpu.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        os.close(fd)


def test_foreign_lease_holder_aborts_before_touching_the_service(campaign):
    """Concurrent client control: a genuinely different process holds the lease."""
    import subprocess
    lease_lock = worker.STATE_ROOT / "leases" / "campaign-gpu.lock"
    lease_lock.parent.mkdir(parents=True, exist_ok=True)
    code = (
        "import fcntl,sys,time;"
        "f=open(sys.argv[1],'a+');"
        "fcntl.flock(f,fcntl.LOCK_EX);"
        "print('held',flush=True);"
        "time.sleep(30)"
    )
    holder = subprocess.Popen([sys.executable, "-c", code, str(lease_lock)],
                              stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        run = campaign()
    finally:
        holder.terminate()
        holder.wait(timeout=5)
    assert run.rc == 1
    assert "GPU lease" in run.progress["abort_reason"]
    assert run.host.unloads == [] and run.host.signals == []
    assert run.attempts == []


def test_stale_lease_is_taken_over_at_startup(campaign):
    """Crash-safe recovery: dead holder's metadata does not block the campaign."""
    lease_dir = worker.STATE_ROOT / "leases"
    lease_dir.mkdir(parents=True, exist_ok=True)
    (lease_dir / "campaign-gpu.json").write_text(json.dumps({
        "pid": 4_000_000, "ppid": 1, "starttime": 7, "cgroup": None, "exe": None,
        "campaign": "campaign-dead", "acquired_at": 1.0, "expires_at": 2.0,
    }))
    run = campaign()
    assert run.rc == 0
    assert "GPU lease: TAKEOVER" in (run.dir / "worker.log").read_text()


def test_lost_lease_aborts_before_the_planned_stop(campaign, monkeypatch):
    """Ownership is revalidated before any destructive action."""
    from optimizer_platform.integrations.benchmarks.gpu_lease_fs import AcquireResult
    from optimizer_platform.modules.benchmarks.gpu_lease import AcquireDecision

    class FakeLease:
        def __init__(self, *args, **kwargs):
            pass

        @property
        def holder(self):
            return None

        def acquire(self, **kwargs):
            return AcquireResult(True, AcquireDecision(True, "ACQUIRE", "fake"))

        def revalidate_before_stop(self, expected):
            return False, "ownership lost in test"

        def release(self):
            pass

    monkeypatch.setattr(worker, "GpuLease", FakeLease)
    run = campaign()
    assert run.rc == 1
    assert "GPU lease" in run.progress["abort_reason"]
    assert run.host.unloads == [] and run.host.signals == []


def test_maintenance_mode_runs_no_benchmark_work(campaign):
    run = campaign("--maintenance")
    assert run.rc == 0
    assert run.progress["phase"] == "MAINTENANCE"
    assert run.progress["terminal"] is True
    assert run.attempts == []
    assert run.host.unloads == [] and run.host.signals == []
