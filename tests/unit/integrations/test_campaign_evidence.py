"""Atomic progress, immutable attempts and post-writer evidence hashing."""

import hashlib
import json
import os
import subprocess
import sys
import threading

import pytest

from optimizer_platform.integrations.benchmarks import campaign_evidence as ev


# ------------------------------------------------ 10. progress


def test_progress_is_never_observed_torn(tmp_path):
    path, stop, bad = tmp_path / "PROGRESS.json", threading.Event(), []
    ev.write_progress(path, phase="RUN", blob="x")

    def read():
        while not stop.is_set():
            try:
                json.loads(path.read_text())
            except Exception as exc:  # noqa: BLE001
                bad.append(exc)

    t = threading.Thread(target=read)
    t.start()
    for i in range(100):
        ev.write_progress(path, phase="RUN", blob="x" * (i * 200))
    stop.set()
    t.join()
    assert bad == [] and json.loads(path.read_text())["revision"] == 101
    assert [p.name for p in tmp_path.iterdir()] == ["PROGRESS.json"]


def test_terminal_progress_cannot_go_back_to_running(tmp_path):
    path = tmp_path / "PROGRESS.json"
    ev.write_progress(path, phase="ABORTED_RESTORE_FAILED", terminal=True)
    with pytest.raises(ev.TerminalStateError):
        ev.write_progress(path, phase="SCREENING")
    ev.write_progress(
        path, phase="ABORTED_RESTORED", terminal=True, restored_by="watchdog"
    )
    assert json.loads(path.read_text())["restored_by"] == "watchdog"


# ------------------------------------------------ 11. attempts


def test_attempts_are_numbered_and_never_overwritten(tmp_path):
    store = ev.AttemptStore(tmp_path)
    a = store.write({"config_id": "cfg", "status": "FAILED"})
    b = store.write({"config_id": "cfg", "status": "PASSED"})
    assert [a["attempt"], b["attempt"]] == [1, 2]
    files = sorted((tmp_path / "attempts" / "cfg").iterdir())
    assert len(files) == 2 and all(not f.stat().st_mode & 0o222 for f in files)
    assert [r["status"] for r in store.read_all()] == ["FAILED", "PASSED"]


def test_tampered_attempt_is_rejected(tmp_path):
    store = ev.AttemptStore(tmp_path)
    store.write({"config_id": "cfg", "status": "FAILED"})
    f = next((tmp_path / "attempts" / "cfg").iterdir())
    f.chmod(0o644)
    f.write_text(f.read_text().replace("FAILED", "PASSED"))
    with pytest.raises(ev.EvidenceError):
        store.read_all()


def test_config_id_cannot_escape_the_attempt_directory(tmp_path):
    with pytest.raises(ValueError):
        ev.AttemptStore(tmp_path).write({"config_id": "../x"})


# ------------------------------------------------ 12. finalization


def test_finalize_refuses_while_another_process_can_write(tmp_path):
    (tmp_path / "a.json").write_text("{}")
    child = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys;f=open(sys.argv[1],'a');print('x',flush=True);sys.stdin.read()",
            str(tmp_path / "worker.log"),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    try:
        child.stdout.read(1)
        assert [w[0] for w in ev.open_writers(tmp_path)] == [child.pid]
        with pytest.raises(ev.WritersActive):
            ev.finalize_evidence(tmp_path, timeout_seconds=0)
        assert not (tmp_path / "SHA256SUMS").exists()
    finally:
        child.stdin.close()
        child.wait(5)
    ev.finalize_evidence(tmp_path, timeout_seconds=0)
    assert ev.verify_evidence_dir(tmp_path) == []


def test_finalize_covers_state_and_logs_and_detects_later_changes(tmp_path):
    for name in (
        "RUN_STATE.json",
        "PROGRESS.json",
        "worker.log",
        "benchmark_summary.json",
    ):
        (tmp_path / name).write_text(name)
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "x.log").write_text("x")
    ev.finalize_evidence(tmp_path, timeout_seconds=0)
    lines = dict(
        reversed(s.split("  "))
        for s in (tmp_path / "SHA256SUMS").read_text().splitlines()
    )
    assert set(lines) == {
        "RUN_STATE.json",
        "PROGRESS.json",
        "worker.log",
        "benchmark_summary.json",
        "logs/x.log",
    }
    assert lines["worker.log"] == hashlib.sha256(b"worker.log").hexdigest()
    (tmp_path / "worker.log").write_text("late write")
    (tmp_path / "new.txt").write_text("late file")
    assert ev.verify_evidence_dir(tmp_path) == [
        "new.txt: not recorded",
        "worker.log: hash mismatch",
    ]


def test_finalize_happens_once(tmp_path):
    (tmp_path / "a").write_text("a")
    ev.finalize_evidence(tmp_path, timeout_seconds=0)
    with pytest.raises(ev.EvidenceError):
        ev.finalize_evidence(tmp_path, timeout_seconds=0)


def test_open_writers_includes_this_process(tmp_path):
    with open(tmp_path / "f", "w"):
        assert ev.open_writers(tmp_path)[0][0] == os.getpid()
    assert ev.open_writers(tmp_path) == []
