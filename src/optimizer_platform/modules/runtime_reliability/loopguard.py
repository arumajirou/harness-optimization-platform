"""Phase D — loop prevention: retry limits, circuit breaker, load/unload loop
detection, idempotency keys."""
from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Callable
from functools import wraps


class BudgetExhaustedError(Exception):
    pass


class CircuitBreaker:
    def __init__(self, fail_threshold: int, reset_s: float, clock: Callable[[], float] = time.monotonic):
        self.fail_threshold = fail_threshold
        self.reset_s = reset_s
        self.clock = clock
        self._failures = 0
        self._last_fail = 0.0

    def record_failure(self) -> None:
        self._failures += 1
        self._last_fail = self.clock()

    def record_success(self) -> None:
        self._failures = 0

    def is_open(self) -> bool:
        if self._failures < self.fail_threshold:
            return False
        return (self.clock() - self._last_fail) < self.reset_s


class RetryBudget:
    def __init__(self, max_attempts: int):
        self.max_attempts = max_attempts
        self.attempts = 0

    def attempt(self) -> None:
        if self.attempts >= self.max_attempts:
            raise BudgetExhaustedError(f"retry budget exhausted ({self.max_attempts})")
        self.attempts += 1


class LoopDetector:
    """Detects repeated load/unload of the SAME operation key within a window."""

    def __init__(self, window_s: float, max_ops: int, clock: Callable[[], float] = time.monotonic):
        self.window_s = window_s
        self.max_ops = max_ops
        self.clock = clock
        self._events: dict[str, list[float]] = defaultdict(list)

    def record(self, op_key: str) -> None:
        now = self.clock()
        events = [t for t in self._events[op_key] if now - t <= self.window_s]
        events.append(now)
        self._events[op_key] = events
        if len(events) > self.max_ops:
            raise RuntimeError(
                f"load/unload loop detected: {op_key} x{len(events)} within {self.window_s}s"
            )


def idempotent(fn: Callable[..., object]) -> Callable[..., object]:
    seen: dict[object, object] = {}

    @wraps(fn)
    def wrapper(key: object, *args: object, **kwargs: object):
        if key in seen:
            return seen[key]
        result = fn(key, *args, **kwargs)
        seen[key] = result
        return result

    return wrapper