"""F07 (Issue #20): telemetry destination permit boundary (validation only).

No transport, no socket, no DNS: this module only decides whether a
destination is permitted, so a refusal happens before any communication can
start (H16: the permit ceiling is local by default and is never widened by
this module).  ``Local-only`` means the loopback hosts; an unknown or missing
destination fails closed.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlparse

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


@dataclass(frozen=True)
class DestinationDecision:
    allowed: bool
    reason: str


@dataclass(frozen=True)
class TelemetryDestinationPolicy:
    """Permitted telemetry destinations; defaults to loopback only."""

    allowed_hosts: frozenset[str] = _LOOPBACK_HOSTS

    def __post_init__(self) -> None:
        object.__setattr__(self, "allowed_hosts", frozenset(self.allowed_hosts))

    @classmethod
    def local_only(cls) -> "TelemetryDestinationPolicy":
        return cls()

    def check(self, destination: str | None) -> DestinationDecision:
        if destination is None or not destination.strip():
            return DestinationDecision(False, "no destination configured; fail closed")
        parsed = urlparse(destination)
        host = (parsed.hostname or "").lower()
        if not host:
            return DestinationDecision(False, "destination has no host")
        if host in self.allowed_hosts:
            return DestinationDecision(True, "host is permitted")
        return DestinationDecision(False, f"host is outside the permitted set: {host}")