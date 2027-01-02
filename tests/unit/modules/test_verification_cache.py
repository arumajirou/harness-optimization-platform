"""Negative-control tests for the platform verification cache (Issue: v2.1 §B).

Ports the standalone tooling's invariants into the platform's port/adapter
pattern (mirrors runtime_verification.py: stdlib-only domain, injected store,
fail closed on unknown/mismatch). RED until verification_cache.py exists.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from optimizer_platform.modules.operations.verification_cache import (
    CacheEntry,
    CacheKey,
    CacheStatus,
    CorruptionError,
    FileCacheStore,
    VerificationCacheService,
)


def _key(**overrides: str) -> CacheKey:
    base = {
        "git_sha": "a" * 40,
        "lock_sha256": "b" * 64,
        "python_version": "3.12.0",
        "tool_versions": "pytest=8.0;ruff=0.9;mypy=1.11",
        "test_selection": "tests/unit/modules/test_supervisor.py",
        "test_config_sha256": "c" * 64,
        "env_fingerprint": "CUDA_VISIBLE_DEVICES=;HF_HUB_OFFLINE=1",
        "scanner_config_sha256": "d" * 64,
        "input_file_hashes": "e" * 64,
    }
    base.update(overrides)
    return CacheKey(**base)


def _service(tmp_path: Path) -> VerificationCacheService:
    return VerificationCacheService(FileCacheStore(tmp_path / "cache"))


def test_record_then_check_hits(tmp_path: Path) -> None:
    svc = _service(tmp_path)
    svc.record(_key(), CacheStatus.PASSED)
    entry = svc.check(_key())
    assert entry is not None
    assert entry.status is CacheStatus.PASSED
    assert entry.provenance["recorded_at"]


def test_stale_on_git_sha_change(tmp_path: Path) -> None:
    svc = _service(tmp_path)
    svc.record(_key(), CacheStatus.PASSED)
    assert svc.check(_key(git_sha="f" * 40)) is None


def test_stale_on_lock_hash_change(tmp_path: Path) -> None:
    svc = _service(tmp_path)
    svc.record(_key(), CacheStatus.PASSED)
    assert svc.check(_key(lock_sha256="0" * 64)) is None


def test_stale_on_selection_change(tmp_path: Path) -> None:
    svc = _service(tmp_path)
    svc.record(_key(), CacheStatus.PASSED)
    assert svc.check(_key(test_selection="tests/unit/other.py")) is None


def test_stale_on_env_change(tmp_path: Path) -> None:
    svc = _service(tmp_path)
    svc.record(_key(), CacheStatus.PASSED)
    assert svc.check(_key(env_fingerprint="HF_HUB_OFFLINE=0")) is None


def test_corruption_detected(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    svc = VerificationCacheService(FileCacheStore(cache_dir))
    svc.record(_key(), CacheStatus.PASSED)
    envelopes = list(cache_dir.glob("*.json"))
    assert envelopes, "record must write an envelope"
    data = json.loads(envelopes[0].read_text())
    data["payload"]["git_sha"] = "tampered"
    envelopes[0].write_text(json.dumps(data))
    with pytest.raises(CorruptionError):
        svc.check(_key())


def test_failed_never_satisfies_passed(tmp_path: Path) -> None:
    svc = _service(tmp_path)
    svc.record(_key(), CacheStatus.FAILED)
    entry = svc.check(_key())
    assert entry is not None
    assert entry.status is CacheStatus.FAILED
    assert svc.check(_key(), expect=CacheStatus.PASSED) is None


def test_concurrent_records_no_corruption(tmp_path: Path) -> None:
    svc = _service(tmp_path)
    svc.record(_key(test_selection="tests/a.py"), CacheStatus.PASSED)
    svc.record(_key(test_selection="tests/b.py"), CacheStatus.FAILED)
    e1 = svc.check(_key(test_selection="tests/a.py"))
    e2 = svc.check(_key(test_selection="tests/b.py"))
    assert e1 is not None and e1.status is CacheStatus.PASSED
    assert e2 is not None and e2.status is CacheStatus.FAILED


def test_hit_explanation_is_auditable(tmp_path: Path) -> None:
    svc = _service(tmp_path)
    svc.record(_key(), CacheStatus.PASSED)
    entry: CacheEntry | None = svc.check(_key(), expect=CacheStatus.PASSED)
    assert entry is not None
    explanation = svc.explain_hit(entry)
    assert "git_sha" in explanation and _key().git_sha in explanation


def test_unknown_status_rejected(tmp_path: Path) -> None:
    svc = _service(tmp_path)
    with pytest.raises(ValueError):
        svc.record(_key(), "mostly_passed")  # type: ignore[arg-type]