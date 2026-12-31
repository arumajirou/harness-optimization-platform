"""RED tests for consumer capability detection and fallback (mission §5).

Honesty rules:
- a consumer with no verified supported integration point is BLOCKED,
  never "integrated"
- detection must not crash when a binary is missing
- registry facts must match what was actually observed on this machine
  (opencode v2.6.5, hermes v1.1.2, codex-cli 0.180.0, dsh 0.1.0-rc.7)
- no invented configuration keys: the registry only carries reasons and
  integration classes, never config snippets
"""
from __future__ import annotations

from optimizer_platform.integrations.executors.consumers import (
    ConsumerStatus,
    detect_consumers,
    fallback_plan,
)

KNOWN = ("opencode", "hermes", "codex", "dsh")


def _fake_resolver(versions: dict[str, str] | None):
    def resolve(name: str) -> tuple[str | None, str | None]:
        if versions is None or name not in versions:
            return None, None
        return f"/usr/local/bin/{name}", versions[name]

    return resolve


def test_all_missing_is_blocked_not_crash():
    statuses = detect_consumers(resolver=_fake_resolver(None))
    assert set(statuses) == set(KNOWN)
    for status in statuses.values():
        assert not status.installed
        assert status.integration == "BLOCKED"
        assert status.reason


def test_installed_without_verified_hook_is_blocked():
    versions = {"opencode": "v2.6.5", "hermes": "1.1.2", "codex": "0.180.0", "dsh": "0.1.0-rc.7"}
    statuses = detect_consumers(resolver=_fake_resolver(versions))
    for name in ("opencode", "codex", "dsh"):
        status = statuses[name]
        assert status.installed
        assert status.version == versions[name]
        # no verified native non-login-shell hook observed for these
        assert status.integration == "BLOCKED"
        assert "hook" in status.reason.lower() or "native" in status.reason.lower()


def test_hermes_native_model_routing_fact():
    versions = {"hermes": "1.1.2"}
    statuses = detect_consumers(resolver=_fake_resolver(versions))
    hermes = statuses["hermes"]
    assert hermes.installed
    # hermes exposes -m/--provider (verified 2026-12-31); model routing is
    # NATIVE, shell-exec integration is not claimed
    assert "provider" in hermes.reason.lower() or hermes.integration == "BLOCKED"


def test_fallback_plan_is_external_executor():
    status = ConsumerStatus(
        name="codex", installed=True, path="/x", version="0.180.0",
        integration="BLOCKED", reason="no supported native hook",
    )
    plan = fallback_plan(status)
    assert plan.executor == "adaptive-executor"
    assert plan.mode == "external_wrapper"
    assert status.name in plan.consumers


def test_fallback_plan_for_absent_consumer_is_noop():
    status = ConsumerStatus(
        name="dsh", installed=False, path=None, version=None,
        integration="BLOCKED", reason="not installed",
    )
    plan = fallback_plan(status)
    assert plan.mode == "none"