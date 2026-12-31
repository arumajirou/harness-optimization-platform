"""Persistent external supervisor (v6.0 §3): task DAG over the existing GoalRun.

Independent of any LLM session: state lives in an atomic JSON checkpoint.
Foundation reused: :mod:`goal_run` (budget/stagnation/recovery) and
:mod:`recovery_goalrun` (evidence criteria, checkpoint semantics). No
duplicate orchestration framework; no recursive agent launch — task executors
are plain callables (CPU-only in preparation mode).
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from optimizer_platform.modules.operations.goal_run import GoalRun

Executor = Callable[["Task"], bool]


@dataclass
class Task:
    task_id: str
    deps: tuple[str, ...] = ()
    criteria: tuple[Callable[[], bool], ...] = ()
    executor: Executor | None = None
    approval: str | None = None  # task-local blocker; blocks only dependents
    retries: int = 0
    max_retries: int = 2

    def state(self) -> str:
        if self.retries > self.max_retries:
            return "FAILED"
        if self.approval:
            return "BLOCKED"
        if not self.deps_ready:
            return "WAITING"
        return "READY"

    deps_ready: bool = True


@dataclass
class Supervisor:
    """Persistent, dependency-aware scheduler with atomic checkpoints (§3/§6)."""

    checkpoint_path: Path
    max_turns: int = 200
    max_no_progress: int = 2
    max_recoveries: int = 3
    max_wall_time_s: int = 14400
    tasks: dict[str, Task] = field(default_factory=dict)
    completed: set[str] = field(default_factory=set)
    blocked: dict[str, str] = field(default_factory=dict)
    started_at: float = field(default_factory=time.time)
    turns: int = 0
    no_progress: int = 0
    recoveries: int = 0
    _goal: GoalRun | None = None

    # ---- checkpoint (§6: atomic, full-state, invalid rejected) ----
    def save(self) -> None:
        payload = {
            "version": 1, "pid": os.getpid(), "started_at": self.started_at,
            "turns": self.turns, "no_progress": self.no_progress, "recoveries": self.recoveries,
            "completed": sorted(self.completed), "blocked": self.blocked,
            "tasks": {tid: {"deps": list(t.deps), "retries": t.retries, "approval": t.approval}
                      for tid, t in self.tasks.items()},
        }
        tmp = self.checkpoint_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, self.checkpoint_path)  # atomic

    @classmethod
    def load(cls, path: Path, task_defs: dict[str, Task] | None = None) -> Supervisor:
        data = json.loads(path.read_text(encoding="utf-8"))  # invalid -> raises (rejected)
        if not isinstance(data, dict) or data.get("version") != 1 or "tasks" not in data:
            raise ValueError("incompatible supervisor checkpoint")
        sup = cls(checkpoint_path=path, turns=int(data["turns"]), no_progress=int(data["no_progress"]),
                  recoveries=int(data["recoveries"]), started_at=float(data["started_at"]),
                  completed=set(data["completed"]), blocked=dict(data["blocked"]))
        for tid, td in data["tasks"].items():
            t = (task_defs or {}).get(tid) or Task(task_id=tid)
            t.deps = tuple(td.get("deps", ()))
            t.retries = int(td.get("retries", 0))
            t.approval = td.get("approval")
            sup.tasks[tid] = t
        return sup

    # ---- scheduling ----
    def ready_tasks(self) -> list[Task]:
        for t in self.tasks.values():
            t.deps_ready = all(d in self.completed for d in t.deps)
        return [t for t in self.tasks.values()
                if t.task_id not in self.completed and t.state() == "READY"]

    def run_once(self) -> str | None:
        """Execute one ready task; returns its id, or a stop reason. Task-local blockers (§6)."""
        if time.time() - self.started_at > self.max_wall_time_s:
            return "STOP_WALL_TIME"
        if self.no_progress >= self.max_no_progress:
            return "STOP_STAGNATION"
        ready = self.ready_tasks()
        if not ready:
            pending = [t.task_id for t in self.tasks.values() if t.task_id not in self.completed]
            return "STOP_WAITING" if pending else "STOP_COMPLETE"
        task = ready[0]
        self.turns += 1
        if self.turns > self.max_turns:
            return "STOP_BUDGET"
        try:
            ok = bool(task.executor(task)) if task.executor else all(c() for c in task.criteria)
        except Exception:  # noqa: BLE001 - failure accounting, never crash the supervisor
            ok = False
        if ok:
            self.completed.add(task.task_id)
            self.no_progress = 0
        else:
            task.retries += 1
            self.no_progress += 1
        self.save()
        return task.task_id if ok else None

    def run_to_completion(self) -> str:
        while True:
            result = self.run_once()
            if result is not None and result.startswith("STOP_"):
                return result

    def status(self) -> dict:
        return {"turns": self.turns, "no_progress": self.no_progress, "recoveries": self.recoveries,
                "completed": sorted(self.completed),
                "blocked": {tid: t.approval for tid, t in self.tasks.items() if t.approval},
                "ready": [t.task_id for t in self.ready_tasks()],
                "remaining": [tid for tid in self.tasks if tid not in self.completed]}


def _task_from_manifest(entry: dict, run_dir: Path, repo_root: Path) -> Task:
    """Manifest -> Task: criteria are evidence-file checks (§10, no invented executors)."""
    from optimizer_platform.modules.operations.recovery_goalrun import json_criterion
    criteria = tuple(json_criterion(f, run_dir, entry.get("required", ["status"]))
                     for f in entry.get("evidence", []))
    return Task(task_id=entry["task_id"], deps=tuple(entry.get("deps", ())), criteria=criteria,
                approval=entry.get("approval"))


def main(argv: list[str] | None = None) -> int:
    """Single-command entrypoint (§10): status | resume | dry-run | stop | approval-report."""
    import argparse

    parser = argparse.ArgumentParser(prog="python -m optimizer_platform.modules.operations.supervisor")
    parser.add_argument("command", choices=("status", "resume", "dry-run", "stop", "approval-report"))
    parser.add_argument("--checkpoint", required=True, type=Path)
    parser.add_argument("--manifest", type=Path, default=None)
    parser.add_argument("--run-dir", type=Path, default=Path("."))
    parser.add_argument("--repo-root", type=Path, default=Path("."))
    args = parser.parse_args(argv)

    if args.command in ("status", "approval-report"):
        sup = Supervisor.load(args.checkpoint)
        out = sup.status() if args.command == "status" else {"approvals_required": sup.status()["blocked"]}
        print(json.dumps(out, indent=1))
        return 0
    if args.command == "stop":
        sup = Supervisor.load(args.checkpoint)
        sup.save()  # idempotent: state already persisted; stop = no further turns
        print(json.dumps({"stopped": True, "checkpoint": str(args.checkpoint)}))
        return 0
    if args.manifest is None:
        parser.error("--manifest is required for resume/dry-run")
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    defs = {e["task_id"]: _task_from_manifest(e, args.run_dir, args.repo_root) for e in manifest["tasks"]}
    if args.checkpoint.exists():
        sup = Supervisor.load(args.checkpoint, task_defs=defs)
    else:
        sup = Supervisor(checkpoint_path=args.checkpoint)
        sup.tasks = defs
        sup.save()
    if args.command == "dry-run":
        print(json.dumps({"ready": sup.status()["ready"], "remaining": sup.status()["remaining"],
                          "executed": 0}, indent=1))
        return 0
    result = sup.run_to_completion()
    print(json.dumps({"result": result, **sup.status()}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())