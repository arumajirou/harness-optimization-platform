"""Readiness and publish identity: PR69_INTEGRATION_PLAN.md §1.

Health 200 alone is never ready: readiness requires health_ok AND
load_confirmed. Publishing must also verify that the served canonical id equals
the requested canonical id (no name-based substitution).
"""

from __future__ import annotations


class ReadinessError(Exception):
    """Readiness gate failed (fail-closed)."""


class PublishIdentityMismatch(Exception):
    """Served identity differs from the requested canonical identity."""


def verify_ready(health_ok: bool, load_confirmed: bool) -> bool:
    return bool(health_ok) and bool(load_confirmed)


def require_ready(health_ok: bool, load_confirmed: bool, detail: str = "") -> None:
    if not verify_ready(health_ok, load_confirmed):
        raise ReadinessError(
            f"not ready (health_ok={health_ok}, load_confirmed={load_confirmed}) {detail}".strip()
        )


def assert_publish_identity(served_canonical_id: str, requested_canonical_id: str) -> None:
    if served_canonical_id != requested_canonical_id:
        raise PublishIdentityMismatch(
            f"served {served_canonical_id!r} != requested {requested_canonical_id!r}"
        )