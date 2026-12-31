"""CPU-only unit tests for the health & recovery controller (runtime hardening Task 7)."""

from optimizer_platform.integrations.models.health import HealthChecker
from optimizer_platform.modules.operations.model_registry import (
    ModelEntry,
    ModelRegistry,
)


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


def _registry() -> ModelRegistry:
    reg = ModelRegistry()
    reg.register(ModelEntry(name="fast", sha256="a" * 64, vram_mib=4096, startup_timeout_seconds=10.0))
    reg.register(ModelEntry(name="slow", sha256="b" * 64, vram_mib=8192, startup_timeout_seconds=120.0))
    return reg


def test_wait_ready_success_after_polls():
    clock = FakeClock()
    state = {"ready_after": 3}
    calls = {"n": 0}

    def probe(model: str) -> bool:
        calls["n"] += 1
        return calls["n"] >= state["ready_after"]

    checker = HealthChecker(
        _registry(),
        probe_readiness=probe,
        probe_inference=lambda m: True,
        sleep=clock.advance,
        clock=clock,
        poll_seconds=1.0,
    )
    assert checker.wait_ready("fast") is True
    assert calls["n"] == 3


def test_per_model_startup_timeout():
    clock = FakeClock()
    checker = HealthChecker(
        _registry(),
        probe_readiness=lambda m: False,
        probe_inference=lambda m: False,
        sleep=clock.advance,
        clock=clock,
        poll_seconds=1.0,
    )
    assert checker.wait_ready("fast") is False  # budget 10s
    assert clock.t == 10.0
    clock.t = 0.0
    assert checker.wait_ready("slow") is False  # budget 120s
    assert clock.t == 120.0


def test_unknown_model_not_ready():
    clock = FakeClock()
    checker = HealthChecker(
        _registry(),
        probe_readiness=lambda m: True,
        probe_inference=lambda m: True,
        sleep=clock.advance,
        clock=clock,
    )
    assert checker.wait_ready("ghost") is False


def test_ready_but_inference_down():
    clock = FakeClock()
    checker = HealthChecker(
        _registry(),
        probe_readiness=lambda m: True,
        probe_inference=lambda m: False,
        sleep=clock.advance,
        clock=clock,
    )
    assert checker.check("fast") == {"readiness": True, "inference": False}


def test_failure_counts_feed_breaker():
    clock = FakeClock()
    counts = {"n": 0}

    def probe(m: str) -> bool:
        counts["n"] += 1
        return False

    checker = HealthChecker(
        _registry(),
        probe_readiness=probe,
        probe_inference=lambda m: False,
        sleep=clock.advance,
        clock=clock,
    )
    checker.check("fast")
    checker.check("fast")
    checker.check("slow")
    assert checker.probe_failure_counts() == {"fast": 2, "slow": 1}
