"""§6/§11: durable goal checkpoint — goal text, criteria names, budgets and
decision history persist independently of the model conversation and are
reloaded after compaction (T11/T12)."""
from __future__ import annotations

import json
import os
from pathlib import Path

from .goal_run import Criterion, Decision, GoalRun


def save_goal_checkpoint(goal: GoalRun, path: Path) -> None:
    payload = {
        "goal": goal.goal,
        "criteria": [c.name for c in goal.criteria],
        "max_turns": goal.max_turns,
        "max_no_progress": goal.max_no_progress,
        "max_recoveries": goal.max_recoveries,
        "turns": goal.turns,
        "no_progress": goal.no_progress,
        "recoveries": goal.recoveries,
        "recovering": goal.recovering,
        "last_finish_reason": goal.last_finish_reason,
        "history": [[t, d.value, list(u)] for t, d, u in goal.history],
    }
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def load_goal_checkpoint(path: Path) -> GoalRun | None:
    path = Path(path)
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    criteria = tuple(Criterion(name=str(n), passed=lambda: False) for n in data["criteria"])
    goal = GoalRun(
        goal=str(data["goal"]),
        criteria=criteria,
        max_turns=int(data["max_turns"]),
        max_no_progress=int(data["max_no_progress"]),
        max_recoveries=int(data["max_recoveries"]),
    )
    goal.turns = int(data["turns"])
    goal.no_progress = int(data["no_progress"])
    goal.recoveries = int(data["recoveries"])
    goal.recovering = bool(data["recovering"])
    goal.last_finish_reason = str(data.get("last_finish_reason", "UNKNOWN"))
    return goal


def required_fields_intact(goal: GoalRun) -> bool:
    """§5.5 protected fields must survive: goal, criteria, budgets, history."""
    return bool(
        goal.goal
        and goal.criteria
        and goal.max_turns > 0
        and goal.max_no_progress > 0
        and all(isinstance(h, tuple) and len(h) == 3 for h in goal.history)
    )