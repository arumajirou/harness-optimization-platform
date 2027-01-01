"""C4 — Active Request Protection: unload is refused while requests are in
flight or streaming; drain timeout records an anomaly and NEVER force-kills."""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field


class UnloadBlockedError(Exception):
    pass


@dataclass(frozen=True)
class DrainTimeoutAnomaly:
    active_requests: tuple[str, ...]
    streaming: tuple[str, ...]
    waited_s: float


@dataclass
class ActiveRequestRegistry:
    _reqs: dict[str, bool] = field(default_factory=dict)

    def enter(self, req_id: str, streaming: bool = False) -> None:
        self._reqs[req_id] = streaming

    def complete(self, req_id: str) -> None:
        self._reqs.pop(req_id, None)

    def count(self, req_id: str) -> int:
        return int(req_id in self._reqs)

    def has_streaming(self) -> bool:
        return any(self._reqs.values())

    def active(self) -> tuple[str, ...]:
        return tuple(sorted(self._reqs))

    def drain(
        self,
        timeout_s: float,
        clock: Callable[[], float] = time.monotonic,
        anomaly_sink: Callable[[DrainTimeoutAnomaly], None] | None = None,
    ) -> bool:
        """Cooperative drain check. Returns True when idle. On busy: record
        anomaly (sink) and return False — the request is left untouched.

        Contract: ``DrainTimeoutAnomaly.waited_s`` records the CONFIGURED
        drain budget (timeout_s), not measured wall time — this check does
        not block; real elapsed time must be measured by the caller if needed."""
        if not self._reqs:
            return True
        if anomaly_sink is not None:
            anomaly_sink(
                DrainTimeoutAnomaly(
                    active_requests=self.active(),
                    streaming=tuple(r for r, s in self._reqs.items() if s),
                    waited_s=timeout_s,
                )
            )
        return False


def unload_guard(registry: ActiveRequestRegistry) -> None:
    if registry.active():
        raise UnloadBlockedError(
            f"unload refused: active requests {registry.active()}"
        )


def guarded_unload(registry: ActiveRequestRegistry, lease_held: bool) -> None:
    """C3 x C4 integration: unload requires BOTH an idle registry and a lease
    held by the unloading party. lease_held=False (or unknown, modeled as
    False) fails closed."""
    if not lease_held:
        raise UnloadBlockedError("unload refused: GPU lease not held (fail-closed)")
    unload_guard(registry)