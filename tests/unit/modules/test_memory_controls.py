"""P08 memory controls m01..m06: split/secret boundaries + persistence."""

from __future__ import annotations

from pathlib import Path

import pytest

from optimizer_platform.modules.execution.memory import LocalMemory


# m01 the test split never enters optimizer memory.
def test_m01_test_split_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        LocalMemory(["validation", "test"])
    mem = LocalMemory({"validation"})
    with pytest.raises(ValueError):
        mem.save("k", "v", "test")


# m02 disallowed splits are rejected.
def test_m02_disallowed_split(tmp_path: Path) -> None:
    mem = LocalMemory({"validation"})
    with pytest.raises(ValueError):
        mem.save("k", "v", "train")


# m03 secret keys and values are rejected, not redacted.
def test_m03_secret_boundary(tmp_path: Path) -> None:
    mem = LocalMemory({"validation"})
    with pytest.raises(ValueError):
        mem.save("api_key", "x", "validation")
    with pytest.raises(ValueError):
        mem.save("k", "password: hunter2", "validation")
    with pytest.raises(ValueError):
        mem.save("k", "Bearer abc123", "validation")
    with pytest.raises(ValueError):
        mem.save("k", "-----BEGIN RSA PRIVATE KEY-----", "validation")


# m04 persistence: entries survive reopen (checkpoint restoration).
def test_m04_persistence(tmp_path: Path) -> None:
    path = tmp_path / "mem.json"
    mem = LocalMemory({"validation"}, path=path)
    mem.save("prompt", "be concise", "validation")
    reopened = LocalMemory({"validation"}, path=path)
    assert reopened.search("prompt", "validation")[0]["value"] == "be concise"


# m05 forget removes entries; cross-split forget is a no-op False.
def test_m05_forget(tmp_path: Path) -> None:
    mem = LocalMemory({"validation", "dev"})
    mem.save("k", "v", "validation")
    assert mem.forget("k", "dev") is False
    assert mem.forget("k", "validation") is True
    assert mem.forget("k", "validation") is False


# m06 search is scoped to the requested split and substring-matches keys.
def test_m06_search_scope(tmp_path: Path) -> None:
    mem = LocalMemory({"validation", "dev"})
    mem.save("task:lint", "ok", "validation")
    mem.save("task:lint-dev", "ok", "dev")
    assert len(mem.search("task:", "validation")) == 1
    assert len(mem.search("task:", "dev")) == 1