"""E2E (slice 11, RED first): gated repair of unresolvable session bindings.

Persisted sessions keep their own model_config; when the registry rewrite
drops that provider, resuming the session fails agent init with
``Unknown provider``.  The repair remaps only unresolvable bindings to the
main config's resolvable default, through a consistent SQLite backup, and
only with --approve.  Messages, sessions and everything else stay intact.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from optimizer_platform.interfaces.cli.model_gateway import main

GATEWAY = "http://127.0.0.1:19091/v1"

HERMES_MAIN = """\
model:
  provider: local-128k
  default: muse-selected-hermes-128k
  base_url: http://127.0.0.1:19091/v1
providers:
  local-128k:
    name: Local LLM-128K
    base_url: http://127.0.0.1:19091/v1
    discover_models: false
    models:
      muse-selected-hermes-128k:
        context_length: 131072
"""


def _fixtures(tmp_path: Path) -> list[str]:
    (tmp_path / "config.yaml").write_text(HERMES_MAIN, encoding="utf-8")
    db = tmp_path / "state.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE sessions (id TEXT, model TEXT, model_config TEXT,"
                " archived INTEGER, profile_name TEXT)")
    con.execute("CREATE TABLE messages (id TEXT, session_id TEXT, content TEXT)")
    con.executemany("INSERT INTO messages VALUES (?, ?, ?)", [
        ("m1", "s-ornith", "historical content"),
        ("m2", "s-good", "other historical content"),
    ])
    con.executemany("INSERT INTO sessions VALUES (?, ?, ?, ?, ?)", [
        ("s-ornith", "ornith15-agent64k",
         json.dumps({"model": "ornith15-agent64k",
                     "provider": "ornith15-agent64k",
                     "base_url": "http://127.0.0.1:18136/v1",
                     "service_tier": "normal"}), 0, "default"),
        ("s-good", "muse-selected-hermes-128k",
         json.dumps({"model": "muse-selected-hermes-128k",
                     "provider": "local-128k"}), 0, ".hermes"),
        ("s-custom", "legacy-model",
         json.dumps({"model": "legacy-model", "provider": "custom"}), 1, "llm-docs"),
    ])
    con.commit()
    con.close()
    (tmp_path / "leveldb").mkdir()
    return ["--opencode-config", str(tmp_path / "missing.json"),
            "--dsh-config", str(tmp_path / "missing-dsh.yaml"),
            "--hermes-config", str(tmp_path / "config.yaml"),
            "--hermes-profiles-dir", str(tmp_path / "no-profiles"),
            "--hermes-desktop-dir", str(tmp_path / "leveldb"),
            "--hermes-state-db", str(db),
            "--no-network"]


def _session_row(db: Path, session_id: str):
    con = sqlite3.connect(db)
    row = con.execute("select model, model_config from sessions where id=?",
                      (session_id,)).fetchone()
    messages = con.execute("select content from messages where session_id=?",
                           (session_id,)).fetchall()
    con.close()
    return row, messages


def test_repair_dry_run_lists_targets_without_touching_db(tmp_path: Path, capsys) -> None:
    base = _fixtures(tmp_path)
    db = tmp_path / "state.db"
    code = main(["repair-sessions", *base, "--output-dir", str(tmp_path / "out")])
    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["repaired"] is False
    assert report["targets"] == ["s-ornith"]  # custom provider + archived stay
    row, _ = _session_row(db, "s-ornith")
    assert row[0] == "ornith15-agent64k"


def test_repair_approved_remaps_only_unresolvable(tmp_path: Path, capsys) -> None:
    base = _fixtures(tmp_path)
    db = tmp_path / "state.db"
    out = tmp_path / "out"
    code = main(["repair-sessions", *base, "--approve", "--output-dir", str(out)])
    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["repaired"] is True
    assert report["backup"] and Path(report["backup"]).is_file()
    row, messages = _session_row(db, "s-ornith")
    config = json.loads(row[1])
    assert row[0] == "muse-selected-hermes-128k"
    assert config["provider"] == "local-128k"
    assert config["model"] == "muse-selected-hermes-128k"
    assert "base_url" not in config  # dead endpoint binding removed
    assert config["service_tier"] == "normal"  # other keys preserved
    assert messages == [("historical content",)]  # session history intact
    # resolvable binding untouched
    row_good, _ = _session_row(db, "s-good")
    assert row_good[0] == "muse-selected-hermes-128k"
    # bare custom provider is a user choice, not rewritten
    row_custom, _ = _session_row(db, "s-custom")
    assert row_custom[0] == "legacy-model"


def test_repair_dry_run_then_approve_records_state(tmp_path: Path, capsys) -> None:
    base = _fixtures(tmp_path)
    db = tmp_path / "state.db"
    code = main(["repair-sessions", *base, "--output-dir", str(tmp_path / "out")])
    assert code == 0  # dry run succeeds
    row, _ = _session_row(db, "s-ornith")
    assert row[0] == "ornith15-agent64k"
    # approved path recorded in state; a second dry run still reports target
    code = main(["repair-sessions", *base, "--approve",
                 "--output-dir", str(tmp_path / "out")])
    assert code == 0
    assert (tmp_path / "out" / "repair-state.json").is_file()
