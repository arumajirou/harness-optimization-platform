"""Persistent external supervisor v6.2 — real asynchronous execution path.

P0 fixes: GoalRun actively drives budgets/stagnation (defect 1); asyncio
scheduling over bounded CPU concurrency with the existing thread pool (2);
code-bound executor allowlist (3); empty criteria rejected (4); acceptance =
executor success AND independently validated evidence (5); cooperative stop
with ownership validation (6); strictly non-mutating dry-run (7); per-task
deadlines with bounded cancellation (8); failed tasks isolated from global
stagnation (9); identity-bearing checkpoints validated on restore (10);
explicit success-status allowlist for evidence (11); sidecars written only by
real validators after checks pass (12).
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import shlex
import signal
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from optimizer_platform.modules.operations.goal_run import Criterion, GoalRun

OK_STATUS = {"verified", "passed", "ok", "success", "observed", "complete", "completed"}
# RP-01/A-01: explicit judge-verdict allowlist. CONDITIONAL_PASS never passes on
# its own — it requires a separate, bound waiver artifact (see _waiver_valid).
VERDICT_PASS_ALLOWLIST = frozenset({"PASS"})
VERDICT_CONDITIONAL = "CONDITIONAL_PASS"
EXECUTOR_ALLOWLIST = ("evidence", "validate_provider_candidates")
MAX_CPU = 8
# RP-03/A-03: argv-only command policy (shell=False everywhere).
_COMMAND_BASES = frozenset({"sha256sum", "sleep", "git", "python", "python3"})
_GIT_READONLY = frozenset({"rev-parse", "log", "status", "diff", "merge-base", "cat-file",
                           "ls-remote", "show", "describe", "rev-list"})
_SHELL_METACHARS = frozenset(";|&$`><\n\r\\")


class SupervisorError(ValueError):
    pass


@dataclass
class Task:
    task_id: str
    deps: tuple[str, ...] = ()
    criteria: tuple[Callable[[], bool], ...] = ()
    executor: str = "evidence"
    command: str | None = None
    approval: str | None = None
    retries: int = 0
    max_retries: int = 2
    deadline_s: float = 300.0
    failed_isolated: bool = False
    # R06: optional structured worker (adapter path).  Returns a WorkerResponse
    # (or raises); the supervisor consumes its termination fields, never guesses.
    worker: Callable[[Task], object] | None = None
    # V5-06: manifest-declared AHE argv; wired to worker_bridge in main().
    ahe_argv: tuple[str, ...] = ()


def _graph_hash(tasks: dict[str, Task]) -> str:
    spec = sorted((t.task_id, list(t.deps), t.executor, t.command, t.approval,
                   list(t.ahe_argv)) for t in tasks.values())
    return hashlib.sha256(json.dumps(spec).encode()).hexdigest()


def _pid_alive(pid: object) -> bool:
    if not isinstance(pid, int):
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True  # EPERM: process exists, just not ours
    except (TypeError, ValueError, ProcessLookupError, OSError):
        return False


@dataclass
class Supervisor:
    checkpoint_path: Path
    run_dir: Path
    repo_root: Path
    max_wall_time_s: float = 14400.0
    tasks: dict[str, Task] = field(default_factory=dict)
    completed: set[str] = field(default_factory=set)
    blocked: dict[str, str] = field(default_factory=dict)
    manifest_sha256: str = ""
    graph_sha256: str = ""
    repo_sha: str = ""
    failure_signature: str = ""
    approval_state: str = ""
    events_path: Path | None = None
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    started_at: float = field(default_factory=time.time)
    _idle_sweeps: int = 0
    goal: GoalRun = field(default_factory=lambda: GoalRun(
        goal="supervisor", max_turns=200, max_no_progress=2, max_recoveries=3,
        criteria=(Criterion(name="_budget_sentinel", passed=lambda: False),)))
    _sem: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(MAX_CPU))

    @property
    def stop_flag(self) -> Path:
        return self.checkpoint_path.with_suffix(".stop")

    def save(self) -> None:
        payload = {"version": 2, "pid": os.getpid(), "started_at": self.started_at,
                   "manifest_sha256": self.manifest_sha256, "graph_sha256": self.graph_sha256,
                   "repo_sha": self.repo_sha, "completed": sorted(self.completed),
                   "blocked": self.blocked, "idle_sweeps": self._idle_sweeps,
                   "denominator": len(self.tasks),
                   "failure_signature": self.failure_signature,
                   "approval_state": self.approval_state,
                   "run_id": self.run_id,
                   "max_wall_time_s": self.max_wall_time_s,
                   "goal": {"turns": self.goal.turns, "no_progress": self.goal.no_progress,
                            "recoveries": self.goal.recoveries},
                   "tasks": {tid: {"deps": list(t.deps), "retries": t.retries, "approval": t.approval,
                                   "executor": t.executor, "command": t.command, "max_retries": t.max_retries,
                                   "ahe_argv": list(t.ahe_argv)}
                             for tid, t in self.tasks.items()}}
        tmp = self.checkpoint_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, self.checkpoint_path)  # atomic

    @classmethod
    def load(cls, path: Path, run_dir: Path, repo_root: Path,
             tasks: dict[str, Task] | None = None, manifest_sha256: str | None = None,
             allow_foreign_pid: bool = False) -> Supervisor:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("version") != 2 or "tasks" not in data:
            raise SupervisorError("incompatible supervisor checkpoint")
        if not allow_foreign_pid and _pid_alive(data.get("pid")) and data.get("pid") != os.getpid():
            raise SupervisorError(f"checkpoint owned by live pid {data.get('pid')}")
        sup = cls(checkpoint_path=path, run_dir=run_dir, repo_root=repo_root,
                  started_at=float(data["started_at"]), completed=set(data["completed"]),
                  blocked=dict(data["blocked"]), _idle_sweeps=int(data.get("idle_sweeps", 0)),
                  max_wall_time_s=float(data.get("max_wall_time_s", 14400.0)))
        sup.manifest_sha256, sup.graph_sha256, sup.repo_sha = (str(data.get(k, "")) for k in
                                                               ("manifest_sha256", "graph_sha256", "repo_sha"))
        g = data.get("goal", {})
        sup.goal.turns, sup.goal.no_progress = int(g.get("turns", 0)), int(g.get("no_progress", 0))
        sup.goal.recoveries = int(g.get("recoveries", 0))
        sup.failure_signature = str(data.get("failure_signature", ""))
        sup.approval_state = str(data.get("approval_state", ""))
        sup.run_id = str(data.get("run_id", sup.run_id))
        denom = data.get("denominator")
        if denom is not None and int(denom) != len(data["tasks"]):
            raise SupervisorError(f"denominator changed: {denom} != {len(data['tasks'])}")
        # RP-02/A-02: validate the CALLER-provided graph against the checkpoint
        # identity BEFORE any checkpoint data is merged — tampered deps,
        # approval, executor or command can no longer be silently reverted.
        if tasks is not None:
            if manifest_sha256 and manifest_sha256 != sup.manifest_sha256:
                raise SupervisorError("manifest changed since checkpoint")
            unknown = set(sup.completed) - set(tasks)
            if unknown:
                raise SupervisorError(f"completed ids absent from task graph: {sorted(unknown)}")
            if _graph_hash(tasks) != sup.graph_sha256:
                raise SupervisorError("task graph differs from checkpoint")
        for tid, td in data["tasks"].items():
            base = (tasks or {}).get(tid)
            if base is not None:
                # defense in depth: identity fields must equal the verified graph
                approval_cleared = (td.get("approval") is None and base.approval
                                    and sup.approval_state.startswith(f"approved:{tid}:"))
                if (tuple(td.get("deps", ())) != base.deps
                        or (td.get("approval") != base.approval and not approval_cleared)
                        or td.get("executor", "evidence") != base.executor
                        or td.get("command") != base.command
                        or tuple(td.get("ahe_argv", ())) != base.ahe_argv):
                    raise SupervisorError(f"checkpoint task fields for {tid!r} differ from verified graph")
                t = copy.deepcopy(base)  # restore into copies; caller objects stay immutable
                if approval_cleared:
                    t.approval = None
            else:
                t = Task(task_id=tid, executor=td.get("executor", "evidence"),
                         command=td.get("command"), approval=td.get("approval"))
                t.deps = tuple(td.get("deps", ()))
            t.retries, t.max_retries = int(td.get("retries", 0)), int(td.get("max_retries", 2))
            sup.tasks[tid] = t
        return sup

    def ready_tasks(self) -> list[Task]:
        return [t for t in self.tasks.values()
                if t.task_id not in self.completed and not t.approval
                and all(d in self.completed for d in t.deps)]

    def remaining_task_ids(self) -> list[str]:
        return [tid for tid in self.tasks if tid not in self.completed]

    def _emit(self, event: str, task_id: str = "", **extra: object) -> None:
        """§4 structured control-path event; only written when events_path is set."""
        if self.events_path is None:
            return
        rec: dict[str, object] = {"event": event, "run_id": self.run_id, "task_id": task_id,
               "session_id": f"session-{task_id}" if task_id else "",
               "request_id": uuid.uuid4().hex, "model_id": "", "provider_id": "",
               "finish_reason": "", "tool_status": "", "exit_code": None,
               "timeout": False, "cancellation": self.stop_flag.exists(),
               "context_compaction": False,
               "remaining_tasks": len(self.remaining_task_ids()),
               "checkpoint_id": self.graph_sha256}
        rec.update(extra)
        with self.events_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, sort_keys=True) + "\n")

    def status(self) -> dict:
        return {"turns": self.goal.turns, "no_progress": self.goal.no_progress,
                "recoveries": self.goal.recoveries, "completed": sorted(self.completed),
                "blocked": {tid: t.approval for tid, t in self.tasks.items() if t.approval},
                "isolated_failures": sorted(tid for tid, t in self.tasks.items() if t.failed_isolated),
                "ready": [t.task_id for t in self.ready_tasks()],
                "remaining": [tid for tid in self.tasks if tid not in self.completed],
                "failure_signature": self.failure_signature,
                "approval_state": self.approval_state,
                "run_id": self.run_id}


def _validate_command(command: str) -> list[str]:
    """RP-03/A-03 (F04a): argv-only allowlist; shell metacharacters rejected."""
    if any(ch in command for ch in _SHELL_METACHARS):
        raise SupervisorError("shell metacharacters are forbidden in commands")
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        raise SupervisorError(f"command not parseable: {exc}") from exc
    if not argv:
        raise SupervisorError("empty command")
    base = argv[0]
    if base not in _COMMAND_BASES:
        raise SupervisorError(f"command {base!r} not in allowlist")
    if base == "sleep":
        if len(argv) != 2 or not argv[1].replace(".", "", 1).isdigit():
            raise SupervisorError("sleep requires a single numeric duration")
    elif base == "git":
        if len(argv) < 2 or argv[1] not in _GIT_READONLY:
            raise SupervisorError("git subcommand not read-only allowlisted")
    elif base in ("python", "python3"):
        if len(argv) < 3 or argv[1] != "-m":
            raise SupervisorError("python requires '-m <module>' (no -c, no script paths)")
        module = argv[2]
        if module != "pytest" and not module.startswith("optimizer_platform"):
            raise SupervisorError(f"module {module!r} not allowlisted")
    return argv


def bind_tasks(manifest: dict, run_dir: Path) -> dict[str, Task]:
    """§3/§4: allowlisted executors only; missing acceptance criteria rejected.

    RP-01: manifest-level ``expected_sha``/``producer`` (or per-task overrides)
    are bound into every evidence criterion. RP-03: commands validated at bind.
    """
    expected_sha = str(manifest.get("expected_sha") or "") or None
    default_producer = str(manifest.get("producer") or "") or None
    tasks: dict[str, Task] = {}
    for e in manifest["tasks"]:
        tid = e["task_id"]
        if tid in tasks:
            raise SupervisorError(f"duplicate task id {tid}")
        ex = e.get("executor", "evidence")
        if ex not in EXECUTOR_ALLOWLIST:
            raise SupervisorError(f"executor {ex!r} not in allowlist")
        command = e.get("command")
        if command is not None:
            _validate_command(command)  # F04a: unsafe commands rejected at bind
        t_expected = str(e.get("expected_sha") or "") or expected_sha
        t_producer = str(e.get("producer") or "") or default_producer
        criteria = tuple(_evidence_criterion(f, run_dir, tuple(e.get("required", ())),
                                             expected_sha=t_expected, producer=t_producer)
                         for f in e.get("evidence", ()))
        if not criteria and ex == "evidence" and not e.get("approval") and command is None and not e.get("ahe_argv"):
            raise SupervisorError(f"task {tid} has no acceptance criteria")
        tasks[tid] = Task(task_id=tid, deps=tuple(e.get("deps", ())), criteria=criteria, executor=ex,
                          command=command, approval=e.get("approval"),
                          max_retries=int(e.get("max_retries", 2)),
                          ahe_argv=tuple(str(a) for a in e.get("ahe_argv", ())))
    validate_graph(tasks)  # §3 T06: cycles and unknown deps rejected at bind
    return tasks


def _waiver_valid(data: dict, expected_sha: str | None) -> bool:
    """RP-01: CONDITIONAL_PASS passes only with an explicit, bound waiver."""
    w = data.get("waiver")
    if not isinstance(w, dict) or w.get("approved") is not True:
        return False
    if not str(w.get("approved_by") or "").strip() or not str(w.get("reason") or "").strip():
        return False
    if expected_sha is not None:
        waived = str(w.get("waived_sha") or data.get("reviewed_sha") or "")
        if waived.lower() != expected_sha.lower():
            return False
    return True


def _evidence_criterion(fname: str, run_dir: Path, required: tuple[str, ...],
                        expected_sha: str | None = None,
                        producer: str | None = None) -> Callable[[], bool]:
    """§11 + RP-01/A-01/A-05/A-06: explicit success allowlist, judge-verdict
    allowlist (FAIL/BLOCKED never laundered by verified:true), candidate-SHA
    binding and producer identity enforcement."""
    def check() -> bool:
        p = run_dir / fname
        if p.suffix != ".json":
            return False
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        if not isinstance(data, dict) or any(data.get(k) in (None, "", []) for k in required):
            return False
        if expected_sha is not None and str(data.get("reviewed_sha") or "").lower() != expected_sha.lower():
            return False  # stale, unrelated or missing candidate SHA
        if producer is not None and data.get("producer") != producer:
            return False  # untrusted / self-reported producer
        verdict = data.get("verdict")
        if verdict is not None:
            v = str(verdict).strip().upper()
            if v in VERDICT_PASS_ALLOWLIST:
                return True
            if v == VERDICT_CONDITIONAL:
                return _waiver_valid(data, expected_sha)
            return False  # FAIL/BLOCKED/unknown never pass, verified:true does not help
        return str(data.get("status", "")).lower() in OK_STATUS or data.get("verified") is True
    return check


def validate_provider_candidates(sidecar: str, run_dir: Path, provider: str,
                                 producer: str = "validate_provider_candidates") -> bool:
    """§12: real read-only validator; writes the sidecar only after checks pass."""
    import urllib.request
    src = run_dir / f"{provider}-provider-candidates.json"
    try:
        cand = json.loads(src.read_text(encoding="utf-8"))
        with urllib.request.urlopen("http://127.0.0.1:19091/v1/models", timeout=5) as r:
            live = {m["id"] for m in json.load(r)["data"]}
    except (OSError, ValueError, KeyError):
        return False
    if cand.get("status") != "prepared_not_active" or not cand.get("candidates"):
        return False
    specs = cand.get("providers") or {}
    if isinstance(specs, list) or not specs:
        specs = {str(i): {} for i in cand.get("candidates", [])} if isinstance(cand.get("candidates"), list) else specs
    if not isinstance(specs, dict):
        return False
    for spec in specs.values():
        if not isinstance(spec, dict):
            return False
        ids = spec.get("models") or spec.get("verify_ids") or []
        if not ids or not set(ids) <= live:
            return False
    out = dict(cand)
    out.update(status="verified", verified=True, validated_against="router /v1/models",
               producer=producer,  # RP-01: evidence carries producer identity
               validation={"validated_at": time.time(), "providers": list(specs)})
    (run_dir / sidecar).write_text(json.dumps(out, indent=1) + "\n")
    return True


def _bounded_subprocess(command: str, timeout: float, max_output_bytes: int = 65536,
                        *, cwd=None, cwd_allowlist=()) -> bool:
    """RP-03/A-03: argv-only (shell=False), sanitized env, killpg on timeout,
    R04: output drained through a bounded pump (memory cap enforced DURING the
    read, not after), whole process group reaped.  Invalid commands are refused
    even when bind was bypassed.

    RP-03 residual: when ``cwd_allowlist`` is given, the child cwd is pinned to
    an allowlisted directory (resolved, so traversal/symlinks cannot escape);
    a missing or disallowed cwd is refused before spawn."""
    import subprocess
    import threading
    try:
        argv = _validate_command(command)
    except SupervisorError:
        return False
    if cwd_allowlist:
        if cwd is None:
            return False
        resolved = Path(cwd).resolve()
        if not any(resolved == root or root in resolved.parents
                   for root in (Path(a).resolve() for a in cwd_allowlist)):
            return False
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONHASHSEED": "0", "LANG": "C.UTF-8"}
    if os.environ.get("PYTHONPATH"):
        env["PYTHONPATH"] = os.environ["PYTHONPATH"]
    try:
        proc = subprocess.Popen(argv, shell=False, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=env, start_new_session=True,
                                cwd=cwd)
    except (OSError, ValueError):
        return False

    total = [0]
    over = [False]

    def _pump(fd: int) -> None:
        try:
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    return
                total[0] += len(chunk)
                if total[0] > max_output_bytes:
                    over[0] = True
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)  # cap exceeded: reap the group
                    except OSError:
                        pass
                    return
        except OSError:
            return

    threads = [threading.Thread(target=_pump, args=(proc.stdout.fileno(),)),  # type: ignore[union-attr]
               threading.Thread(target=_pump, args=(proc.stderr.fileno(),))]  # type: ignore[union-attr]
    for t in threads:
        t.start()
    try:
        rc = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)  # reap the whole process group
        except (OSError, ProcessLookupError):
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        for t in threads:
            t.join(timeout=5)
        return False
    except (OSError, ValueError):
        try:
            proc.kill()
        except (OSError, ValueError):
            pass
        for t in threads:
            t.join(timeout=5)
        return False
    for t in threads:
        t.join(timeout=5)
    return rc == 0 and not over[0]


async def _run_task(sup: Supervisor, task: Task) -> tuple[bool, object]:
    """§5/§8: executor success AND evidence; bounded deadline, cancellation on timeout.
    R06: returns (ok, WorkerResponse-like) so run_async emits the adapter's real
    termination fields; exceptions are isolated (§9), never fatal."""
    from optimizer_platform.modules.operations.goal_run import WorkerResponse

    async def body() -> tuple[bool, object]:
        if task.executor == "validate_provider_candidates":
            provider = "hermes" if "hermes" in task.task_id else "opencode"
            ok = await asyncio.to_thread(validate_provider_candidates,
                                         f"{provider}-provider-candidates-verified.json", sup.run_dir, provider)
            return ok, WorkerResponse(exit_code=0 if ok else 1,
                                      finish_reason="OK" if ok else "ERROR",
                                      provider_id=provider)
        if task.worker is not None:
            resp = await asyncio.to_thread(task.worker, task)
            if not isinstance(resp, WorkerResponse):
                resp = WorkerResponse(exit_code=0, finish_reason="OK") if resp is True else \
                    WorkerResponse(exit_code=1, finish_reason="ERROR")
            ok = resp.exit_code == 0 and not resp.timeout and not resp.cancellation
            return (ok and all(c() for c in task.criteria)), resp
        if task.command:
            # RP-03 residual: pin the child cwd to the allowlisted run_dir/repo_root
            ok = await asyncio.to_thread(_bounded_subprocess, task.command, task.deadline_s,
                                         cwd=sup.run_dir,
                                         cwd_allowlist=(sup.run_dir, sup.repo_root))
            return (ok and all(c() for c in task.criteria)), WorkerResponse(
                exit_code=0 if ok else 1, finish_reason="OK" if ok else "ERROR")
        crit = all(c() for c in task.criteria)
        return crit, WorkerResponse(exit_code=0 if crit else 1,
                                    finish_reason="OK" if crit else "ERROR")

    try:
        async with sup._sem:
            return await asyncio.wait_for(body(), timeout=task.deadline_s)
    except (TimeoutError, OSError, ValueError, RuntimeError, AttributeError, KeyError, TypeError):
        # §9: a broken task is isolated, never fatal to the supervisor
        return False, WorkerResponse(exit_code=1, finish_reason="ERROR", timeout=False)


def validate_graph(tasks: dict[str, Task]) -> None:
    """§5.2: reject cycles and unknown deps before any task starts."""
    unknown = {d for t in tasks.values() for d in t.deps if d not in tasks}
    if unknown:
        raise SupervisorError(f"unknown dependencies: {sorted(unknown)}")
    indeg = {tid: 0 for tid in tasks}
    for t in tasks.values():
        for d in t.deps:
            indeg[t.task_id] += 1
    queue = [tid for tid, n in indeg.items() if n == 0]
    seen = 0
    while queue:
        tid = queue.pop()
        seen += 1
        for t in tasks.values():
            if tid in t.deps:
                indeg[t.task_id] -= 1
                if indeg[t.task_id] == 0:
                    queue.append(t.task_id)
    if seen != len(tasks):
        cyclic = sorted(tid for tid, n in indeg.items() if n > 0)
        raise SupervisorError(f"task graph has a cycle involving: {cyclic}")




async def run_async(sup: Supervisor) -> str:
    """Dependency-aware async loop; failed tasks isolated; cooperative stop."""
    if sup.tasks:
        validate_graph(sup.tasks)

    def stop(reason: str) -> str:
        sup._emit("run_stopped", reason=reason)
        return reason

    while True:
        if sup.stop_flag.exists():
            sup.stop_flag.unlink()
            return stop("STOP_REQUESTED")
        if time.time() - sup.started_at > sup.max_wall_time_s:
            return stop("STOP_WALL_TIME")
        if sup.goal.turns >= sup.goal.max_turns:
            return stop("STOP_BUDGET")
        ready = [t for t in sup.ready_tasks() if t.retries < t.max_retries]
        if not ready:
            remaining = [tid for tid in sup.tasks if tid not in sup.completed]
            if not remaining:
                return stop("STOP_COMPLETE")
            non_approval = [tid for tid in remaining if not sup.tasks[tid].approval]
            if not non_approval:
                # every runnable task is done; only operator-gated tasks remain
                return stop("STOP_APPROVAL_PENDING")
            sup._idle_sweeps += 1
            if sup._idle_sweeps >= sup.goal.max_no_progress:
                return stop("STOP_STAGNATION")
            await asyncio.sleep(0.2)
            continue
        sup._idle_sweeps = 0
        for t in ready:
            sup._emit("task_started", task_id=t.task_id, tool_status="running")
        results = await asyncio.gather(*(_run_task(sup, t) for t in ready))
        for task, (ok, resp) in zip(ready, results, strict=True):
            sup.goal.turns += 1
            extra = {}
            if resp is not None:
                extra = {"finish_reason": getattr(resp, "finish_reason", ""),
                         "exit_code": getattr(resp, "exit_code", None),
                         "timeout": bool(getattr(resp, "timeout", False)),
                         "cancellation": bool(getattr(resp, "cancellation", False)),
                         "provider_id": getattr(resp, "provider_id", ""),
                         "model_id": getattr(resp, "model_id", "")}
            if ok:
                sup.completed.add(task.task_id)
                sup.goal.no_progress = 0
                sup._emit("task_verified", task_id=task.task_id, tool_status="completed", **extra)
            else:
                task.retries += 1
                task.failed_isolated = True  # §9 isolated, never global stagnation
                sup._emit("task_failed", task_id=task.task_id, tool_status="failed", **extra)
        sup.save()


def request_stop(sup: Supervisor) -> bool:
    """§6: cooperative stop; refuses when the checkpoint is owned by another live process."""
    if sup.checkpoint_path.exists():
        data = json.loads(sup.checkpoint_path.read_text(encoding="utf-8"))
        pid = data.get("pid")
        if pid not in (None, os.getpid()) and _pid_alive(pid):
            return False
    sup.stop_flag.write_text(json.dumps({"requested_by_pid": os.getpid(), "at": time.time()}) + "\n", encoding="utf-8")
    return True


def main(argv: list[str] | None = None) -> int:
    import argparse
    parser = argparse.ArgumentParser(prog="python -m optimizer_platform.modules.operations.supervisor")
    parser.add_argument("command", choices=("start", "status", "resume", "dry-run", "stop", "approval-report", "approve"))
    parser.add_argument("--checkpoint", required=True, type=Path)
    parser.add_argument("--manifest", type=Path, default=None)
    parser.add_argument("--run-dir", type=Path, default=Path("."))
    parser.add_argument("--repo-root", type=Path, default=Path("."))
    parser.add_argument("--allow-foreign-pid", action="store_true")
    parser.add_argument("--task-id", default=None)
    parser.add_argument("--approver", default=None)
    args = parser.parse_args(argv)

    def load(tasks: dict[str, Task] | None, msha: str | None) -> Supervisor:
        return Supervisor.load(args.checkpoint, args.run_dir, args.repo_root, tasks=tasks,
                               manifest_sha256=msha, allow_foreign_pid=args.allow_foreign_pid)

    if args.command in ("status", "approval-report"):
        sup = load(None, None)
        out = sup.status() if args.command == "status" else {"approvals_required": sup.status()["blocked"]}
        print(json.dumps(out, indent=1))
        return 0
    if args.command == "stop":
        return 0 if request_stop(load(None, None)) else 1
    if args.command == "approve":
        if not args.task_id or not args.approver or args.manifest is None:
            parser.error("approve requires --manifest --task-id --approver")
        raw_a = args.manifest.read_bytes()
        tasks_a = bind_tasks(json.loads(raw_a), args.run_dir)
        sup_a = load(tasks_a, hashlib.sha256(raw_a).hexdigest())
        task_a = sup_a.tasks.get(args.task_id)
        if task_a is None or not task_a.approval:
            print(json.dumps({"result": "BLOCKED", "reason": "task does not require approval"}))
            return 2
        # Persisted, auditable approval event — the only path that clears a gate.
        task_a.approval = None
        sup_a.approval_state = f"approved:{args.task_id}:{args.approver}"
        sup_a.save()
        print(json.dumps({"result": "APPROVED", "task_id": args.task_id, "approver": args.approver}))
        return 0
    if args.manifest is None:
        parser.error("--manifest is required for start/resume/dry-run")
    if args.command == "start" and args.checkpoint.exists():
        parser.error("checkpoint exists — use 'resume' (start refuses to clobber)")
    raw = args.manifest.read_bytes()
    msha = hashlib.sha256(raw).hexdigest()
    tasks = bind_tasks(json.loads(raw), args.run_dir)
    if args.command == "dry-run":  # §7: strictly non-mutating — never saves
        have = args.checkpoint.exists()
        dry = load(tasks, msha) if have else None
        pool = dry.tasks.values() if dry else tasks.values()
        ready = [t.task_id for t in pool
                 if (dry is None or t.task_id not in dry.completed) and not t.approval
                 and (dry is None or all(d in dry.completed for d in t.deps))]
        remaining = [tid for tid in tasks if dry is None or tid not in dry.completed]
        print(json.dumps({"ready": ready, "remaining": remaining, "executed": 0}, indent=1))
        return 0
    if args.checkpoint.exists():
        sup = load(tasks, msha)
    else:
        import subprocess
        sup = Supervisor(checkpoint_path=args.checkpoint, run_dir=args.run_dir, repo_root=args.repo_root)
        sup.tasks = tasks
        sup.manifest_sha256, sup.graph_sha256 = msha, _graph_hash(tasks)
        try:
            sup.repo_sha = subprocess.run(["git", "-C", str(args.repo_root), "rev-parse", "HEAD"],
                                          capture_output=True, text=True, timeout=10, check=False).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            sup.repo_sha = "unknown"
        sup.save()
    # V5-06: wire manifest-declared AHE tasks through worker_bridge.
    if any(t.ahe_argv for t in sup.tasks.values()):
        from optimizer_platform.modules.operations import worker_bridge as _wb
        try:
            bridge = _wb.build_bridge(args.run_dir)
        except _wb.AHEBlockedError as exc:
            print(json.dumps({"result": "BLOCKED", "reason": str(exc)}))
            return 2
        for _t in sup.tasks.values():
            if _t.ahe_argv:
                def _make(tid: str, argv: tuple[str, ...]):
                    def _worker(_task, _tid=tid, _argv=argv):
                        return _wb.execute_via_ahe(
                            bridge, _wb.BridgeTask(task_id=_tid, argv=list(_argv)),
                            run_id=sup.run_id, workspace=args.run_dir)
                    return _worker
                _t.worker = _make(_t.task_id, _t.ahe_argv)
    result = asyncio.run(run_async(sup))
    print(json.dumps({"result": result, **sup.status()}, indent=1))
    return 0 if result in ("STOP_COMPLETE", "STOP_REQUESTED") else 2


if __name__ == "__main__":
    raise SystemExit(main())