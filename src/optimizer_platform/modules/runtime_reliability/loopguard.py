"""Phase D — loop prevention: retry limits, circuit breaker, load/unload loop
detection, idempotency keys."""
from __future__ import annotations

import threading
import time
from collections import OrderedDict, defaultdict
from collections.abc import Callable
from dataclasses import dataclass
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

    def __init__(
        self,
        window_s: float,
        max_ops: int,
        clock: Callable[[], float] = time.monotonic,
        max_keys: int = 4096,
    ):
        self.window_s = window_s
        self.max_ops = max_ops
        self.clock = clock
        self.max_keys = max_keys
        self._events: dict[str, list[float]] = defaultdict(list)
        self._lock = threading.Lock()

    def record(self, op_key: str) -> None:
        with self._lock:
            now = self.clock()
            for key in list(self._events):
                live = [t for t in self._events[key] if now - t <= self.window_s]
                if live:
                    self._events[key] = live
                else:
                    self._events.pop(key, None)
            if op_key not in self._events and len(self._events) >= self.max_keys:
                raise RuntimeError("load/unload detector key capacity reached")
            events = self._events[op_key]
            events.append(now)
            if len(events) > self.max_ops:
                raise RuntimeError(
                    f"load/unload loop detected: {op_key} x{len(events)} within {self.window_s}s"
                )


@dataclass
class _Flight:
    event: threading.Event
    result: object | None = None
    error: BaseException | None = None


def idempotent(
    fn: Callable[..., object] | None = None,
    *,
    max_entries: int = 4096,
):
    if max_entries < 1:
        raise ValueError("max_entries must be positive")
    if fn is None:
        return lambda wrapped: idempotent(wrapped, max_entries=max_entries)
    seen: OrderedDict[object, object] = OrderedDict()
    pending: dict[object, _Flight] = {}
    lock = threading.Lock()

    @wraps(fn)
    def wrapper(key: object, *args: object, **kwargs: object):
        with lock:
            if key in seen:
                seen.move_to_end(key)
                return seen[key]
            flight = pending.get(key)
            owner = flight is None
            if owner:
                if len(pending) >= max_entries:
                    raise RuntimeError("idempotency in-flight capacity reached")
                flight = _Flight(threading.Event())
                pending[key] = flight
        assert flight is not None
        if not owner:
            flight.event.wait()
            if flight.error is not None:
                raise flight.error
            return flight.result
        try:
            result = fn(key, *args, **kwargs)
        except BaseException as exc:
            with lock:
                flight.error = exc
                pending.pop(key, None)
                flight.event.set()
            raise
        with lock:
            flight.result = result
            if max_entries > 0:
                seen[key] = result
                seen.move_to_end(key)
                while len(seen) > max_entries:
                    seen.popitem(last=False)
            pending.pop(key, None)
            flight.event.set()
        return result

    return wrapper
