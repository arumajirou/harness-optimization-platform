"""C4 — Active Request Protection: unload is refused while requests are in
flight or streaming; drain timeout records an anomaly and NEVER force-kills."""
from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Protocol


class UnloadBlockedError(Exception):
    pass


@dataclass(frozen=True)
class DrainTimeoutAnomaly:
    active_requests: tuple[str, ...]
    streaming: tuple[str, ...]
    waited_s: float


@dataclass
class ActiveRequestRegistry:
    _reqs: dict[str, dict[str, bool]] = field(default_factory=dict)
    _condition: threading.Condition = field(default_factory=threading.Condition, repr=False)

    def enter(self, req_id: str, streaming: bool = False) -> str:
        token = uuid.uuid4().hex
        with self._condition:
            self._reqs.setdefault(req_id, {})[token] = streaming
        return token

    def complete(self, req_id: str, token: str | None = None) -> None:
        with self._condition:
            attempts = self._reqs.get(req_id)
            if not attempts:
                return
            if token is None:
                token = next(iter(attempts))
            attempts.pop(token, None)
            if not attempts:
                self._reqs.pop(req_id, None)
            self._condition.notify_all()

    def count(self, req_id: str) -> int:
        with self._condition:
            return len(self._reqs.get(req_id, {}))

    def has_streaming(self) -> bool:
        with self._condition:
            return any(s for attempts in self._reqs.values() for s in attempts.values())

    def active(self) -> tuple[str, ...]:
        with self._condition:
            return tuple(sorted(self._reqs))

    @contextmanager
    def unload_guard(self) -> Iterator[None]:
        """Hold admission closed while the caller performs an unload."""
        with self._condition:
            if self._reqs:
                raise UnloadBlockedError(f"unload refused: active requests {self.active()}")
            yield

    def drain(
        self,
        timeout_s: float,
        clock: Callable[[], float] = time.monotonic,
        anomaly_sink: Callable[[DrainTimeoutAnomaly], None] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> bool:
        """Cooperative drain check. Returns True when idle. On busy: record
        anomaly (sink) and return False — the request is left untouched.

        Contract: ``DrainTimeoutAnomaly.waited_s`` records measured elapsed
        time. Requests remain admitted while the cooperative drain waits."""
        started = clock()
        deadline = started + max(timeout_s, 0.0)
        with self._condition:
            while self._reqs:
                remaining = deadline - clock()
                if remaining <= 0:
                    break
                self._condition.release()
                try:
                    sleep(min(remaining, 0.05))
                finally:
                    self._condition.acquire()
            if not self._reqs:
                return True
            waited = max(clock() - started, 0.0)
        if anomaly_sink is not None:
            anomaly_sink(
                DrainTimeoutAnomaly(
                    active_requests=self.active(),
                    streaming=tuple(
                        req for req, attempts in self._reqs.items()
                        if any(attempts.values())
                    ),
                    waited_s=waited,
                )
            )
        return False


def unload_guard(registry: ActiveRequestRegistry) -> None:
    if registry.active():
        raise UnloadBlockedError(
            f"unload refused: active requests {registry.active()}"
        )


class LeaseValidator(Protocol):
    def validate(self, record: object) -> bool: ...


def guarded_unload[T](
    registry: ActiveRequestRegistry,
    lease_authority: LeaseValidator,
    lease_record: object,
    unload: Callable[[], T],
) -> T:
    """Verify current lease ownership, then block admission during unload."""
    with registry.unload_guard():
        hold = getattr(lease_authority, "validated_guard", None)
        if callable(hold):
            with hold(lease_record) as valid:
                if not valid:
                    raise UnloadBlockedError("unload refused: GPU lease not held (fail-closed)")
                return unload()
        validate = getattr(lease_authority, "validate", None)
        if not callable(validate) or not validate(lease_record):
            raise UnloadBlockedError("unload refused: GPU lease not held (fail-closed)")
        return unload()
