"""J-05 regression: the existing CircuitBreaker must gate lifecycle/recovery
retry paths (judge: "supervisor 内 breaker 参照 0件" — backoff/gave_up were
independent of the controller breaker, recover() unbounded).

Required: failure thresholds open the breaker; open/half-open/closed
transitions; bounded retries (no restart while open, budget still capped);
recovery after cooldown; duplicate retry suppression; no infinite restart
loops. CPU-only, deterministic FakeClock; reuses ResidencyController's
existing CircuitBreaker implementation.
"""

import pytest
from test_runtime_supervisor import FakeClock, FakeSystemd

from optimizer_platform.modules.operations.model_registry import (
    ModelEntry,
    ModelRegistry,
)
from optimizer_platform.modules.operations.model_residency import CircuitOpen
from optimizer_platform.modules.operations.runtime_state import (
    LifecycleState,
    RuntimeStateStore,
)
from optimizer_platform.modules.operations.runtime_supervisor import (
    RuntimeSupervisor,
    SupervisorError,
    worker_unit,
)


class TogglingHealth:
    def __init__(self):
        self.ok = False

    def wait_ready(self, model):
        return self.ok


def _supervisor(tmp_path, *, clock=None, workers=None, health=None, **ctrl_kw):
    from optimizer_platform.modules.operations.model_residency import (
        ResidencyController,
    )

    clock = clock or FakeClock()
    workers = workers or FakeSystemd()
    controller = ResidencyController(
        budget_mib=16384,
        ttl_seconds=60.0,
        queue_maxsize=8,
        clock=clock,
        **ctrl_kw,
    )
    reg = ModelRegistry()
    reg.register(ModelEntry(name="qwen4", sha256="a" * 64, vram_mib=8192, startup_timeout_seconds=60.0))
    sup = RuntimeSupervisor(
        registry=reg,
        lease=None,
        state_store=RuntimeStateStore(tmp_path / "state.json"),
        workers=workers,
        clock=clock,
        controller=controller,
        health=health,
    )
    return sup, workers, clock


def _fail_once(tmp_path):
    """ensure -> FAILED via health gate, then crash the worker and recover."""
    health = TogglingHealth()
    sup, workers, clock = _supervisor(
        tmp_path, health=health, breaker_threshold=2, breaker_cooldown_seconds=10.0
    )
    with pytest.raises(SupervisorError):
        sup.ensure_model("qwen4")
    assert sup.controller.breaker.state == "closed"  # 1 failure < threshold 2
    workers.active.clear()  # worker died during the failed load
    sup.recover()  # orphan reclaimed -> STOPPED
    assert sup.status()["phase"] == LifecycleState.STOPPED.value
    with pytest.raises(SupervisorError):
        sup.ensure_model("qwen4")  # second failure
    return sup, workers, clock, health


def test_failure_threshold_opens_breaker(tmp_path):
    sup, workers, _, health = _fail_once(tmp_path)
    # threshold reached: the breaker opened through the lifecycle path
    assert sup.controller.breaker.state == "open"
    # a verified successful load closes it again (success wiring)
    health.ok = True
    workers.active.clear()
    sup.recover()
    assert sup.status()["phase"] == LifecycleState.STOPPED.value
    assert sup.ensure_model("qwen4") == "qwen4"
    assert sup.controller.breaker.state == "closed"


def test_backoff_suppressed_while_circuit_open(tmp_path):
    sup, _, _clock, _ = _fail_once(tmp_path)
    assert sup.controller.breaker.state == "open"
    with pytest.raises(SupervisorError) as excinfo:
        sup.backoff("qwen4")  # budget NOT exhausted: suppression is the breaker
    assert "circuit open" in str(excinfo.value)


def test_retry_allowed_after_cooldown(tmp_path):
    sup, _, clock, _ = _fail_once(tmp_path)
    clock.advance(11.0)  # past the 10s cooldown
    assert sup.controller.breaker.state == "half-open"
    delay = sup.backoff("qwen4")  # half-open admits one bounded retry
    assert delay == 1.0


def test_no_infinite_restart_loop(tmp_path):
    sup, _, _clock, _ = _fail_once(tmp_path)
    # budget still caps retries even with the breaker in the path
    sup.controller.breaker.record_success()  # close for the budget test
    for _ in range(8):
        sup.record_restart("qwen4")
    with pytest.raises(SupervisorError) as excinfo:
        sup.backoff("qwen4")
    assert "gave_up" in str(excinfo.value)


def test_duplicate_recover_does_not_double_consume_breaker(tmp_path):
    """Duplicate retry suppression: repeated recover() on an already
    quarantined unit must not record further breaker failures."""
    sup, _, _clock = _supervisor(
        tmp_path, breaker_threshold=2, breaker_cooldown_seconds=10.0
    )
    sup.ensure_model("qwen4")
    unit = worker_unit("qwen4")
    first = sup.recover(proc_table=lambda u: None)
    assert first["quarantined"] == [unit]
    second = sup.recover(proc_table=lambda u: None)
    assert second["quarantined"] == []  # no duplicate retry/quarantine event
    # one failure only: threshold 2 not reached
    assert sup.controller.breaker.state == "closed"


def test_dispatch_circuit_open_is_lifecycle_visible(tmp_path):
    """The breaker exception type stays the existing domain CircuitOpen when
    the request path guards directly (no new exception family)."""
    sup, _, _ = _supervisor(tmp_path, breaker_threshold=1, breaker_cooldown_seconds=60.0)
    sup.ensure_model("qwen4")
    sup.controller.breaker.record_failure()
    assert sup.controller.breaker.state == "open"
    with pytest.raises(CircuitOpen):
        sup.controller.breaker.guard()