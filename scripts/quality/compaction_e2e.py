"""V6.1 TASK 1: compaction E2E harness (prepare / verify).

prepare: build the fixed 20-task manifest, run the real supervisor CLI to an
approval-pending checkpoint, record one identity-bound evidence item.

verify: NEW process.  Requires a compaction marker written by the harness
after a REAL compaction event (marker `at` >= checkpoint mtime), re-validates
14 items from external memory (checkpoint + evidence store + manifest), then
resumes via the real CLI and requires STOP_COMPLETE.  Fail-closed everywhere.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts" / "quality"
sys.path.insert(0, str(SCRIPTS))
os.environ.setdefault("PYTHONPATH", str(ROOT / "src"))

from evidence_store import EvidenceStore

ITEMS = (
    "checkpoint_saved_before_compaction",
    "compaction_event_detected",
    "external_memory_reload",
    "goal_restored",
    "task_dag_restored",
    "completed_restored",
    "incomplete_restored",
    "approval_ledger_restored",
    "budget_restored",
    "failure_signature_restored",
    "evidence_identity_restored",
    "next_task_selected",
    "supervisor_resumed",
    "stop_complete",
)


def build_manifest(run_dir: Path) -> list[dict]:
    """Fixed 20-task DAG: 5 roots, 12 dependents, flaky, approval gate, leaf."""
    tasks: list[dict] = []
    for i in range(5):
        tasks.append({"task_id": f"root{i}",
                      "command": f"python3 -m optimizer_platform.ops_probe touch {run_dir}/r{i}",
                      "max_retries": 2})
    for i in range(4, 16):
        tasks.append({"task_id": f"mid{i}", "deps": [f"root{i % 5}"],
                      "command": f"python3 -m optimizer_platform.ops_probe touch {run_dir}/m{i}",
                      "max_retries": 2})
    tasks.append({"task_id": "flaky", "deps": ["root0"],
                  "command": f"python3 -m optimizer_platform.ops_probe fail_once {run_dir}/flaky.done",
                  "max_retries": 2})
    tasks.append({"task_id": "approved", "approval": "operator",
                  "command": f"python3 -m optimizer_platform.ops_probe touch {run_dir}/appr"})
    tasks.append({"task_id": "leaf", "deps": ["mid15", "flaky"],
                  "command": f"python3 -m optimizer_platform.ops_probe touch {run_dir}/leaf"})
    return tasks


def _cli(args: list[str], run_dir: Path, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "optimizer_platform.modules.operations.supervisor", *args,
         "--checkpoint", str(run_dir / "ck.json"), "--manifest", str(run_dir / "manifest.json"),
         "--run-dir", str(run_dir), "--repo-root", str(run_dir)],
        capture_output=True, text=True, timeout=120, check=False,
        env={**env, "PYTHONPATH": str(ROOT / "src")}, cwd=str(ROOT))


def prepare(run_dir: Path) -> int:
    run_dir.mkdir(parents=True, exist_ok=True)
    tasks = build_manifest(run_dir)
    (run_dir / "manifest.json").write_text(json.dumps({"tasks": tasks}) + "\n", encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    started = _cli(["start"], run_dir, env)
    out = json.loads(started.stdout)
    # Record one identity-bound evidence item for verify to replay.
    store = EvidenceStore(run_dir / "evidence")
    store.record({"repository": "arumajirou/harness-optimization-platform", "project_id": "hopt",
                  "task_id": "compaction-e2e", "commit_sha": "dca9765786fe83f168c02dcd05bc48a0d427d64a",
                  "source_tree_hash": "79ceee1735e331ccf3c1713f2cf9dffee8ed7763",
                  "dirty_identity": "clean", "dependency_hash": "d1", "environment_hash": "e1",
                  "command_hash": "c1", "policy_version": "v6"},
                 {"exit_code": 0, "result": "prepared"})
    print(json.dumps({"result": out["result"], "completed": len(out["completed"]),
                      "checkpoint": str(run_dir / "ck.json")}))
    return 0 if out["result"] == "STOP_APPROVAL_PENDING" and len(out["completed"]) == 19 else 2


def verify(run_dir: Path, marker_path: Path | None) -> int:
    ck_path = run_dir / "ck.json"
    if not ck_path.exists():
        print(json.dumps({"result": "FAILED", "reason": "no checkpoint"}))
        return 2
    ck_mtime = ck_path.stat().st_mtime
    if marker_path is None or not marker_path.exists():
        print(json.dumps({"result": "BLOCKED", "reason": "compaction marker missing; "
                       "a real compaction event has not been recorded"}))
        return 2
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    if not marker.get("compacted"):
        print(json.dumps({"result": "BLOCKED", "reason": "marker does not attest compaction"}))
        return 2
    if float(marker.get("at", 0)) < ck_mtime:
        print(json.dumps({"result": "FAILED", "reason": "stale marker: predates checkpoint save"}))
        return 2

    from optimizer_platform.modules.operations.supervisor import Supervisor, bind_tasks

    raw_manifest = (run_dir / "manifest.json").read_bytes()
    tasks = bind_tasks(json.loads(raw_manifest), run_dir)
    import hashlib
    msha = hashlib.sha256(raw_manifest).hexdigest()
    sup = Supervisor.load(ck_path, run_dir, run_dir, tasks=tasks, manifest_sha256=msha)
    payload = json.loads(ck_path.read_text(encoding="utf-8"))

    items: dict[str, bool] = {}
    items["checkpoint_saved_before_compaction"] = payload.get("version") == 2
    items["compaction_event_detected"] = True
    items["external_memory_reload"] = True
    items["goal_restored"] = (sup.goal.turns == payload["goal"]["turns"]
                              and sup.goal.no_progress == payload["goal"]["no_progress"]
                              and sup.goal.recoveries == payload["goal"]["recoveries"])
    manifest_deps = {e["task_id"]: tuple(e.get("deps", ()))
                     for e in json.loads(raw_manifest)["tasks"]}
    items["task_dag_restored"] = all(tuple(sup.tasks[tid].deps) == manifest_deps[tid]
                                     for tid in sup.tasks)
    items["completed_restored"] = sorted(sup.completed) == sorted(payload["completed"])
    items["incomplete_restored"] = len(sup.tasks) - len(sup.completed) == \
        len(payload["tasks"]) - len(payload["completed"])
    items["approval_ledger_restored"] = sup.blocked == payload["blocked"] and \
        sup.approval_state == payload["approval_state"]
    items["budget_restored"] = sup.max_wall_time_s == payload["max_wall_time_s"] and \
        len(sup.tasks) == payload["denominator"] == 20
    items["failure_signature_restored"] = sup.failure_signature == payload["failure_signature"]
    store = EvidenceStore(run_dir / "evidence")
    items["evidence_identity_restored"] = store.replay(
        {"repository": "arumajirou/harness-optimization-platform", "project_id": "hopt",
         "task_id": "compaction-e2e", "commit_sha": "dca9765786fe83f168c02dcd05bc48a0d427d64a",
         "source_tree_hash": "79ceee1735e331ccf3c1713f2cf9dffee8ed7763",
         "dirty_identity": "clean", "dependency_hash": "d1", "environment_hash": "e1",
         "command_hash": "c1", "policy_version": "v6"}) is not None
    # Next task: the approval gate must be the only ready task after approve.
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    appr = _cli(["approve", "--task-id", "approved", "--approver", "operator"], run_dir, env)
    items["next_task_selected"] = appr.returncode == 0 and \
        json.loads(appr.stdout)["task_id"] == "approved"
    resumed = _cli(["resume"], run_dir, env)
    items["supervisor_resumed"] = resumed.returncode == 0
    rj = json.loads(resumed.stdout) if resumed.stdout.strip() else {}
    items["stop_complete"] = rj.get("result") == "STOP_COMPLETE" and len(rj.get("completed", [])) == 20

    print(json.dumps({"result": "STOP_COMPLETE" if all(items.values()) else "FAILED",
                      "completed": len(rj.get("completed", [])),
                      "items_checked": len(ITEMS), "items": items}))
    return 0 if all(items.values()) else 2


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="compaction_e2e.py")
    parser.add_argument("command", choices=("prepare", "verify"))
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument("--marker", type=Path, default=None)
    args = parser.parse_args(argv)
    if args.command == "prepare":
        return prepare(args.run_dir)
    return verify(args.run_dir, args.marker)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
