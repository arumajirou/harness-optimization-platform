"""Slice 7 (RED first): consumer-persisted state readers.

Hermes Desktop persists the manual composer pick in Electron localStorage
(leveldb) and every session persists its own model_config in state.db.  A
config rewrite that drops a provider must be detectable against BOTH stores,
because the gateway failure mode is a stored selection whose provider no
longer resolves (``agent init failed: Unknown provider ...``).
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from optimizer_platform.integrations.model_gateway.sources import (
    read_hermes_config,
    read_hermes_desktop_selection,
    read_hermes_sessions,
)


def _chromium_value(text: str) -> bytes:
    """Chromium localStorage leveldb value: [len][0x01][utf-8 string]."""
    encoded = text.encode("utf-8")
    return bytes([1 + len(encoded)]) + b"\x01" + encoded


def _entry(key: str, value: str) -> bytes:
    return b"\x00\x01" + key.encode("utf-8") + _chromium_value(value)


def _write_leveldb(tmp_path: Path, name: str, payload: bytes) -> Path:
    directory = tmp_path / "leveldb"
    directory.mkdir(exist_ok=True)
    (directory / name).write_bytes(payload)
    return directory


HERMES_WITH_DEAD_PROVIDER = """\
model:
  provider: local-192k
  default: swift-seppia-192k
  context_length: 196608
providers:
  local-192k:
    name: Local LLM-192K
    base_url: http://127.0.0.1:19091/v1
    discover_models: false
    models:
      swift-seppia-192k:
        context_length: 196608
  ornith15-agent64k:
    name: Ornith 1.5 35B Agent64K
    base_url: http://127.0.0.1:18136/v1
    discover_models: false
    models:
      ornith15-agent64k:
        context_length: 65536
"""


def test_desktop_selection_decodes_last_write(tmp_path: Path) -> None:
    # Two writes of the same keys in one log: the later offset must win.
    payload = (
        _entry("hermes.desktop.composer.provider", "ornith15-agent64k")
        + _entry("hermes.desktop.composer.model", "ornith15-agent64k")
        + _entry("hermes.desktop.composer.provider", "local-128k")
        + _entry("hermes.desktop.composer.model", "muse-selected-hermes-128k")
        + _entry("hermes.desktop.composer.model-source", "manual")
    )
    directory = _write_leveldb(tmp_path, "000492.log", payload)
    selection = read_hermes_desktop_selection(directory)
    assert selection is not None
    assert selection.provider == "local-128k"
    assert selection.model == "muse-selected-hermes-128k"
    assert selection.source == "manual"
    assert len(selection.source_sha256) == 64


def test_desktop_selection_distinguishes_model_from_model_source(tmp_path: Path) -> None:
    # "hermes.desktop.composer.model" is a prefix of "...model-source";
    # the model key must not decode the -source entry's value.
    payload = (
        _entry("hermes.desktop.composer.model-source", "manual")
        + _entry("hermes.desktop.composer.model", "swift-all-adapters-128k")
    )
    directory = _write_leveldb(tmp_path, "000001.log", payload)
    selection = read_hermes_desktop_selection(directory)
    assert selection is not None
    assert selection.model == "swift-all-adapters-128k"
    assert selection.source == "manual"


def test_desktop_selection_prefers_wal_over_compacted_tables(tmp_path: Path) -> None:
    # The active .log carries the newest writes; older .ldb tables must not
    # override them regardless of file-number ordering.
    stale = _entry("hermes.desktop.composer.provider", "ornith15-agent64k")
    fresh = _entry("hermes.desktop.composer.provider", "local-512k")
    directory = tmp_path / "leveldb"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "000493.ldb").write_bytes(stale)
    (directory / "000492.log").write_bytes(fresh)
    selection = read_hermes_desktop_selection(directory)
    assert selection is not None
    assert selection.provider == "local-512k"


def test_desktop_selection_missing_dir_or_keys(tmp_path: Path) -> None:
    assert read_hermes_desktop_selection(tmp_path / "nope") is None
    directory = _write_leveldb(tmp_path, "000001.log", b"unrelated bytes only")
    assert read_hermes_desktop_selection(directory) is None


def _make_state_db(path: Path) -> None:
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE sessions (id TEXT, model TEXT, model_config TEXT, archived INTEGER,"
        " profile_name TEXT)"
    )
    con.execute(
        "INSERT INTO sessions VALUES (?, ?, ?, ?, ?)",
        (
            "20260829_000344_20933b",
            "ornith15-agent64k",
            json.dumps({"model": "ornith15-agent64k", "provider": "ornith15-agent64k",
                        "service_tier": "normal"}),
            0,
            "default",
        ),
    )
    con.execute(
        "INSERT INTO sessions VALUES (?, ?, ?, ?, ?)",
        ("20261231_090000_aaaa", "swift-seppia-192k", None, 1, ".hermes"),
    )
    con.execute(
        "INSERT INTO sessions VALUES (?, ?, ?, ?, ?)",
        ("20261231_091000_bbbb", "fallback-model", "{not json", 0, None),
    )
    con.commit()
    con.close()


def test_read_hermes_sessions_parses_stored_model_config(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    _make_state_db(db)
    refs = read_hermes_sessions(db)
    by_id = {ref.session_id: ref for ref in refs}
    assert by_id["20260829_000344_20933b"].provider == "ornith15-agent64k"
    assert by_id["20260829_000344_20933b"].model == "ornith15-agent64k"
    assert by_id["20260829_000344_20933b"].archived is False
    # null model_config falls back to the model column
    assert by_id["20261231_090000_aaaa"].provider is None
    assert by_id["20261231_090000_aaaa"].model == "swift-seppia-192k"
    assert by_id["20261231_090000_aaaa"].archived is True
    # unparseable model_config does not raise; model column still reported
    assert by_id["20261231_091000_bbbb"].provider is None
    assert by_id["20261231_091000_bbbb"].model == "fallback-model"


def test_read_hermes_sessions_missing_db_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        read_hermes_sessions(tmp_path / "nope.db")


def test_read_hermes_sessions_without_table_returns_empty(tmp_path: Path) -> None:
    db = tmp_path / "empty.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE unrelated (x INTEGER)")
    con.commit()
    con.close()
    assert read_hermes_sessions(db) == ()


def test_hermes_snapshot_exposes_provider_ids_and_top_context(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text(HERMES_WITH_DEAD_PROVIDER, encoding="utf-8")
    snap = read_hermes_config(path)
    # provider_ids lists every declared provider, including ones whose
    # models are all dead-endpoints; entries only cover base_url-bearing ones.
    assert snap.provider_ids == ("local-192k", "ornith15-agent64k")
    assert snap.top_level_context == 196608
    assert {e.provider_id for e in snap.entries} == {"local-192k", "ornith15-agent64k"}
