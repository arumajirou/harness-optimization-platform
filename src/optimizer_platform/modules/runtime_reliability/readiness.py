"""Health false-positive guard: an HTTP 200 health endpoint while a model is
still loading must NOT be treated as ready (confirmed Basalt defect from the
2026-12-31 incident). Readiness requires BOTH a healthy endpoint AND an
explicit load-completion confirmation."""
from __future__ import annotations


class ReadinessError(Exception):
    pass


def verify_ready(health_ok: bool, load_confirmed: bool) -> bool:
    """Ready only when the endpoint is healthy AND loading is confirmed done.
    health_ok alone (200 during loading) is never ready."""
    return bool(health_ok) and bool(load_confirmed)


def require_ready(health_ok: bool, load_confirmed: bool, detail: str = "") -> None:
    if not verify_ready(health_ok, load_confirmed):
        raise ReadinessError(
            f"not ready (health_ok={health_ok}, load_confirmed={load_confirmed})"
            + (f": {detail}" if detail else "")
        )
