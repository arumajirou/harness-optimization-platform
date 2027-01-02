"""V6.1 TASK 1: real-compaction E2E — prepare / verify in separate processes.

`prepare` runs the supervisor CLI to an approval-pending checkpoint.
`verify` runs in a NEW process: it requires a compaction marker (written by
the harness session AFTER a real compaction event, newer than the checkpoint),
re-validates all 14 items from external memory, then resumes to STOP_COMPLETE.
No marker -> fail-closed.  In-process restore alone is never sufficient.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts" / "quality"
sys.path.insert(0, str(SCRIPTS))

from compaction_e2e import ITEMS, build_manifest  # noqa: E402  (sys.path setup must run first)


def _run(args: list[str], env: dict) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPTS / "compaction_e2e.py"), *args],
                          capture_output=True, text=True, timeout=120, check=False,
                          env=env, cwd=str(ROOT))


def _env(tmp_path: Path) -> dict:
    return {**os.environ, "PYTHONPATH": str(ROOT / "src")}


def test_build_manifest_is_20_tasks_with_gate():
    tasks = build_manifest(Path("/tmp/x"))
    assert len(tasks) == 20
    gated = [t for t in tasks if t.get("approval")]
    assert len(gated) == 1


def test_prepare_then_verify_new_process_stop_complete(tmp_path):
    env = _env(tmp_path)
    prep = _run(["prepare", "--run-dir", str(tmp_path)], env)
    assert prep.returncode == 0, prep.stderr
    data = json.loads(prep.stdout)
    assert data["result"] == "STOP_APPROVAL_PENDING"
    assert data["completed"] == 19

    # No marker yet -> verify must refuse (fail-closed), not pass.
    no_mark = _run(["verify", "--run-dir", str(tmp_path)], env)
    assert no_mark.returncode == 2
    assert "compaction" in (no_mark.stdout + no_mark.stderr).lower()

    # Real harness writes the marker after an actual compaction event.
    marker = tmp_path / "compaction.marker.json"
    marker.write_text(json.dumps({"compacted": True, "session_id": "ses_real",
                                  "harness": "opencode", "at": __import__("time").time()}) + "\n")
    ver = _run(["verify", "--run-dir", str(tmp_path), "--marker", str(marker)], env)
    assert ver.returncode == 0, ver.stdout + ver.stderr
    out = json.loads(ver.stdout)
    assert out["result"] == "STOP_COMPLETE"
    assert out["completed"] == 20
    assert out["items_checked"] == len(ITEMS)
    assert all(v is True for v in out["items"].values())


def test_verify_rejects_stale_marker(tmp_path):
    env = _env(tmp_path)
    prep = _run(["prepare", "--run-dir", str(tmp_path)], env)
    assert prep.returncode == 0
    marker = tmp_path / "compaction.marker.json"
    marker.write_text(json.dumps({"compacted": True, "session_id": "s", "harness": "opencode",
                                  "at": 1.0}) + "\n")  # epoch: older than checkpoint
    ver = _run(["verify", "--run-dir", str(tmp_path), "--marker", str(marker)], env)
    assert ver.returncode == 2
    assert "stale" in (ver.stdout + ver.stderr).lower()
