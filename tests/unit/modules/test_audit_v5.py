"""V5: hook-bridge real execution, evidence identity, pinned AHE, CLI wiring."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts" / "quality"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(ROOT / "src"))

from evidence_store import EvidenceStore  # noqa: E402  (sys.path setup must run first)
from hook_bridge import (  # noqa: E402
    handle_notification,
    make_argv_runner,
)


def full_inputs(**over):
    base = {
        "repository": "arumajirou/harness-optimization-platform",
        "project_id": "hopt",
        "task_id": "V5-02",
        "commit_sha": "4d52e40192786719b6f5f3baa815dd6a0557f8ee",
        "source_tree_hash": "tree1",
        "dirty_identity": "clean",
        "dependency_hash": "dep1",
        "environment_hash": "env1",
        "command_hash": "cmd1",
        "policy_version": "v5",
    }
    base.update(over)
    return base


def test_v5_02_no_verifier_is_fail_closed(tmp_path):
    store = EvidenceStore(tmp_path / "ev")
    payload = {"repository": "r", "project_id": "hopt", "task_id": "T1",
               "head_sha": "sha1", "source_tree_hash": "t", "dirty_identity": "clean",
               "dependency_hash": "d", "environment_hash": "e", "command_hash": "c",
               "policy_version": "v5", "changed_paths": ["a.py"]}
    # no runner -> must not PASS
    result = handle_notification(payload, store, None)
    assert result["action"] == "blocked"
    assert result["evidence"] is None


def test_v5_02_real_argv_runner_exit_code_and_timeout(tmp_path):
    runner = make_argv_runner([sys.executable, "-m", "optimizer_platform.ops_probe", "touch", str(tmp_path / "m")], timeout=10)
    out = runner(None)
    assert out["exit_code"] == 0 and (tmp_path / "m").exists()
    with pytest.raises(ValueError):
        make_argv_runner(["python3", "-c", "import os; os.system('x')"])
    with pytest.raises(ValueError):
        make_argv_runner(["rm", "-rf", "/"])
    slow = make_argv_runner([sys.executable, "-m", "optimizer_platform.ops_probe", "sleep30", str(tmp_path / "s")], timeout=1)
    assert slow(None)["exit_code"] == 124


def test_v5_03_identity_required_and_content_change_invalidates(tmp_path):
    store = EvidenceStore(tmp_path / "ev")
    with pytest.raises(ValueError):
        store.record({"head": "sha1"}, {"exit_code": 0})
    inputs = full_inputs()
    store.record(inputs, {"exit_code": 0, "result": "ok"})
    assert store.replay(inputs) == {"exit_code": 0, "result": "ok"}
    # same HEAD/path, changed source tree -> no replay
    assert store.replay(full_inputs(source_tree_hash="tree2")) is None
    # FAIL never replays
    store.record(full_inputs(task_id="T2"), {"exit_code": 1})
    assert store.replay(full_inputs(task_id="T2")) is None


def test_v5_03_legacy_head_mismatch_is_fail_closed(tmp_path):
    # v3/v4 mixed JSON: top-level head vs nested v4 head disagree
    p = tmp_path / "legacy.json"
    p.write_text(json.dumps({"head": "aaa", "v4": {"head": "bbb"}, "status": "PASS",
                             "evidence": {"exit_code": 0}, "evidence_hash": "x"}))
    assert EvidenceStore(tmp_path).load_legacy(p) is None


def test_v5_05_ahe_revision_pin_blocks_unpinned_checkout(tmp_path, monkeypatch):
    from optimizer_platform.modules.operations import worker_bridge as wb
    assert wb.AHE_PINNED_REVISION == "f61cb148fb4068677a16e45a973f29ce197d95ad"
    monkeypatch.setenv("AHE_SRC", "/home/az/repo-check/agent_harness_engineering/src")
    with pytest.raises(wb.AHEBlockedError):
        wb.verify_ahe_revision(Path("/home/az/repo-check/agent_harness_engineering/src"))
    monkeypatch.delenv("AHE_SRC", raising=False)
    with pytest.raises(wb.AHEBlockedError):
        wb.resolve_ahe_src()


def test_v5_04_twenty_duplicate_notifications_one_run(tmp_path):
    store = EvidenceStore(tmp_path / "ev")
    payload = {"repository": "r", "project_id": "hopt", "session_id": "s1", "task_id": "T1",
               "head_sha": "sha1", "source_tree_hash": "t", "dirty_identity": "clean",
               "dependency_hash": "d", "environment_hash": "e", "command_hash": "c",
               "policy_version": "v5", "changed_paths": ["a.py"]}
    runs = [0]
    def runner():
        runs[0] += 1
        return {"exit_code": 0, "result": "ok"}
    results = [handle_notification(payload, store, runner) for _ in range(20)]
    assert runs[0] == 1
    assert [r["action"] for r in results] == ["run"] + ["replay"] * 19
    # different project / session must not share evidence
    other = dict(payload, project_id="loto")
    assert handle_notification(other, store, runner)["action"] == "run"
    assert runs[0] == 2


def test_v5_06_supervisor_cli_ahe_manifest_blocked_without_pin(tmp_path):
    manifest = {"tasks": [{"task_id": "t1", "ahe_argv": [sys.executable, "-c", "pass"]}]}
    mp = tmp_path / "m.json"
    mp.write_text(json.dumps(manifest))
    proc = subprocess.run(
        [sys.executable, "-m", "optimizer_platform.modules.operations.supervisor", "start",
         "--checkpoint", str(tmp_path / "ck.json"), "--manifest", str(mp),
         "--run-dir", str(tmp_path), "--repo-root", str(tmp_path)],
        check=False, capture_output=True, text=True, timeout=30, env={**__import__("os").environ, "AHE_SRC": "/nonexistent/src"},
        cwd=str(ROOT))
    assert proc.returncode == 2
    assert "BLOCKED" in proc.stdout or "BLOCKED" in proc.stderr


def test_v5_08_cli_twenty_tasks_stop_and_resume_new_process(tmp_path):
    # 20 tasks: deps + independent + flaky (fail once via marker) + approval gate
    tasks = []
    for i in range(5):
        tasks.append({"task_id": f"root{i}", "command": f"python3 -m optimizer_platform.ops_probe touch {tmp_path}/r{i}", "max_retries": 2})
    for i in range(4, 16):
        tasks.append({"task_id": f"mid{i}", "deps": [f"root{i % 5}"], "command": f"python3 -m optimizer_platform.ops_probe touch {tmp_path}/m{i}", "max_retries": 2})
    tasks.append({"task_id": "flaky", "deps": ["root0"], "command": f"python3 -m optimizer_platform.ops_probe fail_once {tmp_path}/flaky.done", "max_retries": 2})
    tasks.append({"task_id": "approved", "approval": "operator", "command": f"python3 -m optimizer_platform.ops_probe touch {tmp_path}/appr"})
    tasks.append({"task_id": "leaf", "deps": ["mid15", "flaky"], "command": f"python3 -m optimizer_platform.ops_probe touch {tmp_path}/leaf"})
    assert len(tasks) == 20
    mp = tmp_path / "manifest.json"
    mp.write_text(json.dumps({"tasks": tasks}))
    ck = tmp_path / "ck.json"
    env = {**__import__("os").environ, "PYTHONPATH": str(ROOT / "src")}
    def run(*args):
        return subprocess.run([sys.executable, "-m", "optimizer_platform.modules.operations.supervisor", *args,
                               "--checkpoint", str(ck), "--manifest", str(mp),
                               "--run-dir", str(tmp_path), "--repo-root", str(tmp_path)],
                              check=False, capture_output=True, text=True, timeout=60, env=env, cwd=str(ROOT))
    first = run("start")
    # approval gate stops before leaf? leaf deps only mid/flaky; approved blocks STOP_APPROVAL_PENDING only when all others done
    assert first.returncode == 2
    out1 = json.loads(first.stdout)
    assert out1["result"] == "STOP_APPROVAL_PENDING", out1
    assert len(out1["completed"]) == 19
    # approve through the CLI (persisted, auditable), then resume in a new process
    appr = run("approve", "--task-id", "approved", "--approver", "operator")
    assert appr.returncode == 0, appr.stderr
    second = run("resume")
    assert second.returncode == 0, second.stderr
    out2 = json.loads(second.stdout)
    assert out2["result"] == "STOP_COMPLETE"
    assert len(out2["completed"]) == 20
