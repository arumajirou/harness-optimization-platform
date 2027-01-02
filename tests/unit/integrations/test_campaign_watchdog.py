"""Watchdog lifecycle: it outlives the worker, cleans up by identity and restores."""

import json
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from recovery_fakes import LEASES, FakeHost

from optimizer_platform.integrations.benchmarks import campaign_evidence as ev
from optimizer_platform.integrations.benchmarks import campaign_watchdog as wd
from optimizer_platform.integrations.benchmarks.host_probe import ProcessIdentity
from optimizer_platform.integrations.benchmarks.service_recovery import (
    RestorePolicy,
    discover,
)

WORKER = ProcessIdentity(900, 1, 4000, "/user.slice/worker.service", "/usr/bin/python3")
POLICY = RestorePolicy(
    budget_seconds=120,
    load_timeout_seconds=60,
    poll_seconds=5,
    confirmations=2,
    settle_seconds=1,
    max_triggers=2,
)


def _campaign(tmp_path, host, *, hard_deadline=10_000.0):
    host.procs[WORKER.pid] = WORKER
    host.load("orig-512k")
    original = discover(host).service
    d = tmp_path / "campaign"
    d.mkdir()
    wd.write_config(
        d,
        wd.WatchdogConfig(
            worker=WORKER,
            hard_deadline=hard_deadline,
            router_url="http://unused",
            router_unit="router.service",
            lease_paths=LEASES,
            progress_mirror=str(tmp_path / "PROGRESS.json"),
        ),
    )
    return d, original


def _supervise(d, host, **kw):
    return wd.supervise(
        d,
        host,
        poll_seconds=5,
        kill_grace_seconds=20,
        restore_policy=POLICY,
        restore_attempts=2,
        **kw,
    )


def _worker_dies(host):
    host.procs.pop(WORKER.pid)


def test_worker_death_after_stop_restores_original_and_finalizes_evidence(tmp_path):
    host = FakeHost()
    d, original = _campaign(tmp_path, host)
    wd.require_restoration(d, original, {})
    host.evict()
    ev.write_progress(d / "PROGRESS.json", phase="SCREENING", campaign=str(d))
    host.at(12, lambda: _worker_dies(host))

    assert _supervise(d, host) == 0

    progress = json.loads((d / "PROGRESS.json").read_text())
    assert progress["phase"] == ev.ABORTED_RESTORED and progress["terminal"]
    assert progress["restored_by"] == "watchdog"
    assert (
        json.loads((tmp_path / "PROGRESS.json").read_text())["phase"]
        == ev.ABORTED_RESTORED
    )
    assert host.serving["model"] == "orig-512k"
    assert ev.verify_evidence_dir(d) == []


def test_live_worker_is_left_alone(tmp_path):
    host = FakeHost()
    d, original = _campaign(tmp_path, host)
    wd.require_restoration(d, original, {})
    host.evict()
    seen = []
    host.at(60, lambda: (seen.append(list(host.chats)), _worker_dies(host)))
    _supervise(d, host)
    assert seen == [[]] and host.signals == []


def test_reused_worker_pid_counts_as_dead(tmp_path):
    host = FakeHost()
    d, original = _campaign(tmp_path, host)
    wd.require_restoration(d, original, {})
    host.evict()
    host.procs[900] = ProcessIdentity(900, 1, 9999, "/other", "/bin/other")
    assert _supervise(d, host) == 0
    assert host.signals == []  # the unrelated process survives


def test_nothing_stopped_means_nothing_restored(tmp_path):
    host = FakeHost()
    d, _ = _campaign(tmp_path, host)
    host.load("other-512k")
    _worker_dies(host)
    assert _supervise(d, host) == 0
    assert host.chats == [] and host.serving["model"] == "other-512k"
    assert (
        json.loads((d / "PROGRESS.json").read_text())["phase"]
        == ev.ABORTED_SERVICE_UNTOUCHED
    )


def test_worker_terminal_state_is_kept_when_it_already_restored(tmp_path):
    host = FakeHost()
    d, original = _campaign(tmp_path, host)
    wd.require_restoration(d, original, {})
    wd.restoration_done(d)
    ev.write_progress(d / "PROGRESS.json", phase=ev.COMPLETED, terminal=True)
    _worker_dies(host)
    assert _supervise(d, host) == 0
    assert json.loads((d / "PROGRESS.json").read_text())["phase"] == ev.COMPLETED
    assert host.chats == []


def test_watchdog_retries_restoration_the_worker_failed(tmp_path):
    host = FakeHost()
    d, original = _campaign(tmp_path, host)
    wd.require_restoration(d, original, {})
    host.evict()
    ev.write_progress(
        d / "PROGRESS.json", phase=ev.COMPLETED_RESTORE_FAILED, terminal=True
    )
    _worker_dies(host)
    assert _supervise(d, host) == 0
    assert json.loads((d / "PROGRESS.json").read_text())["phase"] == ev.COMPLETED


def test_failed_restoration_is_reported_with_its_reason(tmp_path):
    host = FakeHost()
    d, original = _campaign(tmp_path, host)
    wd.require_restoration(d, original, {})
    host.load("other-512k")
    _worker_dies(host)
    assert _supervise(d, host) == 1
    progress = json.loads((d / "PROGRESS.json").read_text())
    assert progress["phase"] == ev.ABORTED_RESTORE_FAILED
    assert "OTHER_MODEL_IN_USE" in progress["restore"]["reason"]
    assert host.serving["model"] == "other-512k"
    assert ev.verify_evidence_dir(d) == []


def test_owned_engine_is_terminated_by_identity_before_restoring(tmp_path):
    host = FakeHost()
    d, original = _campaign(tmp_path, host)
    wd.require_restoration(d, original, {})
    host.evict()
    engine = ProcessIdentity(700, 1, 7000, "/w", "/bin/engine")
    host.procs[700] = engine
    host.procs[701] = ProcessIdentity(701, 1, 7777, "/x", "/bin/reused")
    wd.OwnedProcesses(d).add(engine, ProcessIdentity(701, 1, 7001, "/w", "/bin/engine"))
    _worker_dies(host)
    assert _supervise(d, host) == 0
    assert {pid for pid, _ in host.signals} == {700}
    assert 701 in host.procs


def test_overdue_worker_is_terminated_then_restored(tmp_path):
    host = FakeHost()
    d, original = _campaign(tmp_path, host, hard_deadline=50.0)
    wd.require_restoration(d, original, {})
    host.evict()
    assert _supervise(d, host) == 0
    assert (900, signal.SIGTERM) in host.signals
    assert host.now >= 50
    assert host.serving["model"] == "orig-512k"


def test_stuck_worker_is_killed_after_grace(tmp_path):
    host = FakeHost()
    d, original = _campaign(tmp_path, host, hard_deadline=10.0)
    wd.require_restoration(d, original, {})
    host.evict()
    real = host.signal

    def only_kill(identity, sig):
        if sig != signal.SIGKILL:
            host.signals.append((identity.pid, int(sig)))
            return True
        return real(identity, sig)

    host.signal = only_kill
    assert _supervise(d, host) == 0
    assert host.signals[:1] == [(900, signal.SIGTERM)]
    assert (900, signal.SIGKILL) in host.signals


def test_mirror_of_a_newer_campaign_is_not_overwritten(tmp_path):
    host = FakeHost()
    d, _ = _campaign(tmp_path, host)
    ev.atomic_write_json(
        tmp_path / "PROGRESS.json", {"campaign": "/newer", "phase": "SCREENING"}
    )
    _worker_dies(host)
    _supervise(d, host)
    assert json.loads((tmp_path / "PROGRESS.json").read_text())["campaign"] == "/newer"


# ------------------------------------------------------------ frozen code and arming


def test_frozen_watchdog_runs_without_the_repository(tmp_path):
    d = tmp_path / "campaign"
    d.mkdir()
    script = wd.freeze_code(d)
    out = subprocess.run(
        [sys.executable, "-I", "-B", str(script), "--self-check"],
        cwd="/",
        capture_output=True,
        text=True,
        timeout=30,
        env={},
    )
    assert out.returncode == 0, out.stderr
    assert str(d) in out.stdout  # modules resolved from the frozen copy
    assert not list(d.rglob("__pycache__"))


def test_command_is_a_separate_systemd_user_unit(tmp_path):
    cmd = wd.unit_command(tmp_path / "w.py", tmp_path, "unit-x")
    assert cmd[0] == "systemd-run" and "--user" in cmd and "--unit=unit-x" in cmd
    assert not {"--scope", "--pty"} & set(cmd)


class _Systemd:
    """Fake systemd-run/systemctl; optionally starts a watchdog that reports ready."""

    def __init__(self, d, host, *, ident, main_pid=None, rc=0):
        self.d, self.host, self.ident, self.main_pid, self.rc = (
            d,
            host,
            ident,
            main_pid,
            rc,
        )

    def __call__(self, cmd, **kw):
        if cmd[0] == "systemd-run":
            if self.ident and self.rc == 0:
                self.host.procs[self.ident.pid] = self.ident
                ev.atomic_write_json(
                    self.d / "watchdog-ready.json", {"identity": self.ident.to_dict()}
                )
            return subprocess.CompletedProcess(
                cmd, self.rc, "", "boom" if self.rc else ""
            )
        return subprocess.CompletedProcess(
            cmd, 0, f"{self.main_pid or (self.ident.pid if self.ident else 0)}\n", ""
        )


@pytest.mark.parametrize(
    "ident, main_pid, rc, code",
    [
        (
            ProcessIdentity(950, 1, 5000, "/user.slice/wd.service", "/usr/bin/python3"),
            None,
            0,
            None,
        ),
        (
            ProcessIdentity(950, 1, 5000, WORKER.cgroup, "/usr/bin/python3"),
            None,
            0,
            "cgroup",
        ),
        (
            ProcessIdentity(950, 1, 5000, "/user.slice/wd.service", "/usr/bin/python3"),
            951,
            0,
            "MainPID",
        ),
        (None, None, 0, "ready"),
        (None, None, 1, "boom"),
    ],
)
def test_arming_requires_a_running_independent_watchdog(
    tmp_path, ident, main_pid, rc, code
):
    host = FakeHost()
    d, _ = _campaign(tmp_path, host)
    run = _Systemd(d, host, ident=ident, main_pid=main_pid, rc=rc)
    if code is None:
        assert wd.arm(d, host, unit="u", run=run, timeout_seconds=10) == ident
        assert wd.is_alive(d, host)
        host.procs.pop(950)
        assert not wd.is_alive(d, host)
    else:
        with pytest.raises(wd.WatchdogError, match=code):
            wd.arm(d, host, unit="u", run=run, timeout_seconds=10)


def test_watchdog_code_is_standard_library_only():
    import ast

    base = Path(wd.__file__).parent
    for name in wd.FROZEN_MODULES:
        for node in ast.walk(ast.parse((base / name).read_text())):
            names = (
                [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else ([node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            )
            for n in names:
                top = n.split(".")[0]
                assert top in sys.stdlib_module_names or n.startswith(
                    "optimizer_platform.integrations.benchmarks"
                )
