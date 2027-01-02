"""Watchdog decisions with fake probes, starts and clock; no real process is started."""

import json

import pytest

from optimizer_platform.integrations.models.service_watchdog import (
    ServiceWatchdog,
    WatchTarget,
)

ROUTER = WatchTarget(
    name="router",
    health_url="http://127.0.0.1:19091/health",
    start_command=("systemctl", "--user", "start", "opencode-llama-swap.service"),
    unit="opencode-llama-swap.service",
    max_restarts=2,
    base_backoff_seconds=10,
)


class Fake:
    def __init__(self):
        self.up = {}
        self.active = {}
        self.starts = []
        self.fail_start = False
        self.now = 1000.0

    def probe(self, url):
        return self.up.get(url, False)

    def is_active(self, unit):
        return self.active.get(unit, False)

    def start(self, command):
        self.starts.append(tuple(command))
        if self.fail_start:
            raise OSError("boom")

    def clock(self):
        return self.now


@pytest.fixture
def fake():
    return Fake()


def _watchdog(tmp_path, fake, *targets):
    return ServiceWatchdog(
        tmp_path / "state",
        targets or (ROUTER,),
        probe=fake.probe,
        start=fake.start,
        is_active=fake.is_active,
        clock=fake.clock,
    )


def _history(tmp_path):
    return [
        json.loads(line)
        for line in (tmp_path / "state" / "history.jsonl").read_text().splitlines()
    ]


def test_healthy_service_is_left_alone(tmp_path, fake):
    fake.up[ROUTER.health_url] = True
    assert _watchdog(tmp_path, fake).check_once() == {"router": "healthy"}
    assert fake.starts == []


def test_abnormal_exit_is_restarted(tmp_path, fake):
    assert _watchdog(tmp_path, fake).check_once() == {"router": "restarted"}
    assert fake.starts == [ROUTER.start_command]
    assert [e["event"] for e in _history(tmp_path)] == ["restart_attempt"]


def test_recovery_is_recorded_and_resets_budget(tmp_path, fake):
    dog = _watchdog(tmp_path, fake)
    dog.check_once()
    fake.now += 10
    fake.up[ROUTER.health_url] = True
    assert dog.check_once() == {"router": "healthy"}
    assert _history(tmp_path)[-1]["event"] == "recovered"
    assert dog._load("router").restarts == 0


def test_intentional_stop_is_never_restarted(tmp_path, fake):
    dog = _watchdog(tmp_path, fake)
    dog.intentional_stop("router")
    assert dog.check_once() == {"router": "intentional_stop"}
    assert fake.starts == []


def test_resume_allows_restart_again(tmp_path, fake):
    dog = _watchdog(tmp_path, fake)
    dog.intentional_stop("router")
    dog.resume("router")
    assert dog.check_once() == {"router": "restarted"}


def test_unit_that_is_already_active_is_not_started_twice(tmp_path, fake):
    fake.active[ROUTER.unit] = True
    assert _watchdog(tmp_path, fake).check_once() == {"router": "starting"}
    assert fake.starts == []


def test_backoff_grows_and_blocks_early_restarts(tmp_path, fake):
    dog = _watchdog(tmp_path, fake)
    assert dog.check_once() == {"router": "restarted"}
    assert dog.check_once() == {"router": "waiting_backoff"}
    fake.now += 9.9
    assert dog.check_once() == {"router": "waiting_backoff"}
    fake.now += 0.2
    assert dog.check_once() == {"router": "restarted"}
    assert dog._load("router").next_allowed == fake.now + 20


def test_restart_limit_is_enforced_and_reported(tmp_path, fake):
    dog = _watchdog(tmp_path, fake)
    for _ in range(2):
        dog.check_once()
        fake.now += 1000
    fake.now += 1000
    assert dog.check_once() == {"router": "gave_up"}
    fake.now += 10_000
    assert dog.check_once() == {"router": "gave_up"}
    assert len(fake.starts) == 2
    assert _history(tmp_path)[-1]["event"] == "gave_up"


def test_start_failure_is_recorded_without_the_command(tmp_path, fake):
    fake.fail_start = True
    secret_target = WatchTarget(
        name="opencode",
        health_url="http://127.0.0.1:4096/",
        start_command=("opencode", "serve", "--password", "hunter2"),
    )
    dog = _watchdog(tmp_path, fake, secret_target)
    assert dog.check_once() == {"opencode": "start_failed"}
    text = (tmp_path / "state" / "history.jsonl").read_text()
    assert "start_failed" in text and "OSError" in text and "hunter2" not in text


def test_a_401_from_the_probe_counts_as_running(monkeypatch):
    import urllib.error

    from optimizer_platform.integrations.models import service_watchdog as module

    class Unauthorized:
        def open(self, url, timeout=None):
            raise urllib.error.HTTPError(url, 401, "Unauthorized", None, None)

    monkeypatch.setattr(module, "_OPENER", Unauthorized())
    assert module.probe_http("http://127.0.0.1:4096/") is True


@pytest.mark.parametrize(
    "kwargs",
    [
        {"health_url": "http://example.com/health"},
        {"health_url": "https://127.0.0.1/health"},
        {"start_command": ()},
        {"name": "bad name"},
        {"max_restarts": -1},
    ],
)
def test_invalid_targets_are_rejected(kwargs):
    values = {
        "name": "x",
        "health_url": "http://127.0.0.1:1/",
        "start_command": ("true",),
    }
    with pytest.raises(ValueError):
        WatchTarget(**{**values, **kwargs})


def test_duplicate_names_are_rejected(tmp_path, fake):
    with pytest.raises(ValueError):
        _watchdog(tmp_path, fake, ROUTER, ROUTER)
