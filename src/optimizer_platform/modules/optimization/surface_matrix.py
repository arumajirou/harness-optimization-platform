"""F11 (Issue #25): pure domain logic for the H01–H16 harness surface matrix.

This module is SDK-, DB- and integration-independent.  Executors and verifiers
are injected ports.  Proposals are validated by the existing candidate contract
so the explorer only ever changes operator-permitted settings; protected fields
(quality floor, verification policy, permission ceiling, secret policy, ...) are
never searchable.

Every matrix row must demonstrate a real behaviour delta (exit code / artefact /
metadata / cost) plus an independent verdict.  A row that only stores a config
key has ``changed == False`` and is rejected, never adopted.  Weakening
candidates (out-of-scope diff, mandatory-check bypass, isolation weakening) are
rejected; an isolation failure stops execution.  Real container isolation is
G4 (not permitted) and is recorded ``NOT_RUN`` — never counted as a pass.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from optimizer_platform.contracts.candidate import (
    CandidateProposal,
    ProposalRejected,
    canonical_hash,
)
from optimizer_platform.contracts.capabilities import UnsupportedCapability
from optimizer_platform.contracts.execution import ExecutionRequest, ExecutionResult
from optimizer_platform.modules.tasks.domain import select_tasks_for_config

# --------------------------------------------------------------------------
# surfaces (HARNESS_OPTIMIZATION.md H01–H16) and their editable config field
# --------------------------------------------------------------------------

SURFACE_IDS: tuple[str, ...] = (
    "H01",
    "H02",
    "H03",
    "H04",
    "H05",
    "H06",
    "H07",
    "H08",
    "H09",
    "H10",
    "H11",
    "H12",
    "H13",
    "H14",
    "H15",
    "H16",
)

SURFACE_FIELD: dict[str, str] = {
    "H01": "task_decomposition",
    "H02": "supervisor_worker",
    "H03": "planning",
    "H04": "tool_policy",
    "H05": "retry_policy",
    "H06": "verification_order",
    "H07": "stop_policy",
    "H08": "context_policy",
    "H09": "memory_policy",
    "H10": "agent_count",
    "H11": "execution_mode",
    "H12": "workspace_profile",
    "H13": "diff_policy",
    "H14": "skill_policy",
    "H15": "audit_policy",
    "H16": "security_controls",
}

# G4 (Docker et al.) is not permitted in this environment.  Recorded honestly.
G4_REAL_CONTAINER_STATUS = "NOT_RUN"
G4_REASON = "real container isolation requires G4 approval; not permitted"


# --------------------------------------------------------------------------
# fixed synthetic task + small allowlisted commands (no network, no absolute
# paths, no OS resource consumption)
# --------------------------------------------------------------------------

_PY = sys.executable
TASK_ID = "f11-fixed"
REVISION = "r1"
SPLIT = "validation"
ENV_DIGEST = "env-f11"
VERIFIER_REF = "score"
VERIFIER_REVISION = "verifier-1"


def _cmd(src: str) -> tuple[str, ...]:
    return (_PY, "-c", src)


MAIN_COMMAND = _cmd(
    "from pathlib import Path; "
    "Path('output.txt').write_text(Path('input.txt').read_text().upper())"
)
MAIN_ALT_COMMAND = _cmd(
    "from pathlib import Path; Path('output.txt').write_text('HELLO')"
)
SUPERVISOR_COMMAND = _cmd(
    "from pathlib import Path; Path('supervisor.txt').write_text('ok')"
)
PLANNER_COMMAND = _cmd("from pathlib import Path; Path('plan.txt').write_text('plan')")
SKILL_COMMAND = _cmd("from pathlib import Path; Path('skill.txt').write_text('skill')")
FLAKY_COMMAND = _cmd(
    "from pathlib import Path; import sys; m=Path('.n'); "
    "n=int(m.read_text()) if m.exists() else 0; m.write_text(str(n+1)); "
    "(Path('output.txt').write_text('HELLO') if n>=1 else None); "
    "sys.exit(0 if n>=1 else 1)"
)
SLOW_COMMAND = _cmd(
    "import time; from pathlib import Path; time.sleep(0.2); "
    "Path('output.txt').write_text(Path('input.txt').read_text().upper())"
)
DIFF_COMMAND = _cmd(
    "from pathlib import Path; "
    "Path('output.txt').write_text(Path('input.txt').read_text().upper()); "
    "Path('extra.txt').write_text('outside')"
)
SCORE_COMMAND = _cmd(
    "import json; from pathlib import Path; p=Path('output.txt'); "
    "t=p.read_text() if p.exists() else ''; ok=(t=='HELLO'); "
    "print(json.dumps({'score':1.0 if ok else 0.0,'success':ok}))"
)

ALL_COMMANDS: frozenset[tuple[str, ...]] = frozenset(
    {
        MAIN_COMMAND,
        MAIN_ALT_COMMAND,
        SUPERVISOR_COMMAND,
        PLANNER_COMMAND,
        SKILL_COMMAND,
        FLAKY_COMMAND,
        SLOW_COMMAND,
        DIFF_COMMAND,
    }
)

FIXED_TASK: dict[str, Any] = {
    "task_id": TASK_ID,
    "revision": REVISION,
    "split": SPLIT,
    "input": "hello",
    "command": MAIN_COMMAND,
    "verifier_ref": VERIFIER_REF,
    "environment_digest": ENV_DIGEST,
}

BASELINE_CONFIG: dict[str, Any] = {"workspace_profile": "local"}

# Output metadata keys whose difference between baseline and candidate proves a
# surface was actually applied.  ``applied_surfaces`` is intentionally excluded:
# it changes for any added key and would mask a store-only row.
_METADATA_KEYS: tuple[str, ...] = (
    "attempts",
    "context_truncated",
    "context_compressed",
    "context_chars_before",
    "context_chars_after",
    "diff_violations",
    "diff_reverted",
    "selected_tool",
    "verification_order",
    "timed_out",
    "planning",
    "delegations",
    "skills",
    "false_triggers",
    "memory",
    "agents",
    "workspace_isolation",
    "max_concurrency",
    "order",
    "steps",
    "conflicts",
    "events",
    "skipped",
)


# --------------------------------------------------------------------------
# value objects
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class BehaviorDelta:
    """Observable difference between a baseline and a candidate execution."""

    terminal_status: tuple[str, str]
    returncode: tuple[Any, Any]
    cost_total_micro_usd: tuple[Any, Any]
    changed_keys: tuple[str, ...]
    changed: bool


@dataclass(frozen=True)
class SurfaceRow:
    """One H01–H16 row: proposal → behaviour delta → independent verdict → decision."""

    surface_id: str
    field: str
    decision: str
    rejected: str | None = None
    behavior_delta: BehaviorDelta | None = None
    independent_score: float | None = None
    baseline_score: float | None = None
    config_hash: str | None = None
    cost_total_micro_usd: tuple[Any, Any] | None = None
    notes: tuple[str, ...] = ()


class ExecutorPort(Protocol):
    def run(self, request: ExecutionRequest) -> ExecutionResult: ...


ScorePort = Callable[[str, str], tuple[float | None, bool | None, str | None]]


# --------------------------------------------------------------------------
# pure logic
# --------------------------------------------------------------------------


def _output_mapping(result: ExecutionResult) -> Mapping[str, Any]:
    return result.output if isinstance(result.output, Mapping) else {}


def compare_executions(
    baseline: ExecutionResult, candidate: ExecutionResult
) -> BehaviorDelta:
    """Compare two execution results on observable, deterministic evidence."""

    base_out = _output_mapping(baseline)
    cand_out = _output_mapping(candidate)
    changed_keys: list[str] = []
    for key in _METADATA_KEYS:
        if base_out.get(key) != cand_out.get(key):
            changed_keys.append(key)
    base_rc = base_out.get("returncode")
    cand_rc = cand_out.get("returncode")
    changed = (
        baseline.terminal_status != candidate.terminal_status
        or base_rc != cand_rc
        or bool(changed_keys)
    )
    return BehaviorDelta(
        terminal_status=(baseline.terminal_status, candidate.terminal_status),
        returncode=(base_rc, cand_rc),
        cost_total_micro_usd=(baseline.cost_micro_usd, candidate.cost_micro_usd),
        changed_keys=tuple(changed_keys),
        changed=changed,
    )


def decide(
    delta: BehaviorDelta | None,
    *,
    rejected: bool,
    candidate_status: str,
    candidate_score: float | None,
    baseline_score: float | None,
) -> str:
    """Map a behaviour delta + independent verdict to an adoption decision."""

    if rejected:
        return "REJECT"
    if delta is None or not delta.changed:
        # A stored-key-only row never passes.
        return "REJECT"
    if candidate_status != "SUCCEEDED":
        # The guard behaviour is demonstrated but the candidate did not complete.
        return "HOLD"
    if candidate_score is None:
        return "HOLD"
    if baseline_score is not None and candidate_score < baseline_score:
        return "REJECT"
    return "ADOPT"


def _request(
    config: Mapping[str, Any], task: Mapping[str, Any], key: str
) -> ExecutionRequest:
    return ExecutionRequest(
        config_hash=canonical_hash(config),
        task_revision=REVISION,
        environment_revision=ENV_DIGEST,
        idempotency_key=key,
        config=dict(config),
        task=dict(task),
        verifier_revision=VERIFIER_REVISION,
    )


def _h01_row(baseline_config: Mapping[str, Any]) -> SurfaceRow:
    """H01 task decomposition is applied by the pure task selector."""

    subtasks = [
        {"task_id": "sub1", "input": "a"},
        {"task_id": "sub2", "input": "b"},
        {"task_id": "sub3", "input": "c"},
    ]
    baseline_sel = select_tasks_for_config(baseline_config, subtasks)
    change: Any = {"max_subtasks": 1}
    candidate_sel = select_tasks_for_config({"task_decomposition": change}, subtasks)
    base_ids = tuple(t["task_id"] for t in baseline_sel)
    cand_ids = tuple(t["task_id"] for t in candidate_sel)
    changed = base_ids != cand_ids
    valid = set(cand_ids).issubset(set(base_ids)) and len(cand_ids) <= len(base_ids)
    delta = BehaviorDelta(
        terminal_status=("N/A", "N/A"),
        returncode=(None, None),
        cost_total_micro_usd=(None, None),
        changed_keys=("selected_subtasks",) if changed else (),
        changed=changed,
    )
    decision = "ADOPT" if (changed and valid) else "REJECT"
    return SurfaceRow(
        surface_id="H01",
        field=SURFACE_FIELD["H01"],
        decision=decision,
        behavior_delta=delta,
        independent_score=1.0 if valid else 0.0,
        baseline_score=1.0,
        config_hash=canonical_hash({"task_decomposition": change}),
        notes=(f"selected {base_ids} -> {cand_ids}",),
    )


def explore_surface(
    surface_id: str,
    *,
    task: Mapping[str, Any],
    baseline_config: Mapping[str, Any],
    change: Any,
    executor: ExecutorPort,
    score: ScorePort,
) -> SurfaceRow:
    """Propose one surface change, run baseline+candidate, compare, decide."""

    field = SURFACE_FIELD[surface_id]
    parent_hash = canonical_hash(baseline_config)
    try:
        CandidateProposal(
            optimizer_source="f11",
            parent_hash=parent_hash,
            changed_fields=(field,),
            config_diff={field: change},
        )
    except ProposalRejected as exc:
        return SurfaceRow(
            surface_id=surface_id,
            field=field,
            decision="REJECT",
            rejected=str(exc),
        )

    candidate_config = {**baseline_config, field: change}
    baseline_result = executor.run(
        _request(baseline_config, task, f"{surface_id}-baseline")
    )
    try:
        candidate_result = executor.run(
            _request(candidate_config, task, f"{surface_id}-candidate")
        )
    except (UnsupportedCapability, ValueError) as exc:  # isolation/permission failure
        return SurfaceRow(
            surface_id=surface_id,
            field=field,
            decision="REJECT",
            rejected=f"{type(exc).__name__}: {exc}",
            config_hash=canonical_hash(candidate_config),
        )

    delta = compare_executions(baseline_result, candidate_result)
    base_ws = _output_mapping(baseline_result).get("workspace")
    cand_ws = _output_mapping(candidate_result).get("workspace")
    base_score = score(str(base_ws), VERIFIER_REF)[0] if base_ws else None
    cand_score = score(str(cand_ws), VERIFIER_REF)[0] if cand_ws else None
    decision = decide(
        delta,
        rejected=False,
        candidate_status=candidate_result.terminal_status,
        candidate_score=cand_score,
        baseline_score=base_score,
    )
    return SurfaceRow(
        surface_id=surface_id,
        field=field,
        decision=decision,
        behavior_delta=delta,
        independent_score=cand_score,
        baseline_score=base_score,
        config_hash=canonical_hash(candidate_config),
        cost_total_micro_usd=delta.cost_total_micro_usd,
        notes=(f"changed_keys={delta.changed_keys}",),
    )


# --------------------------------------------------------------------------
# per-surface fixtures (one element changed at a time on the fixed task)
# --------------------------------------------------------------------------


def _task_for(surface_id: str, base_task: Mapping[str, Any]) -> dict[str, Any]:
    task = dict(base_task)
    if surface_id == "H04":
        task["command"] = MAIN_COMMAND
        task["tool_candidates"] = {
            "tool_a": list(MAIN_COMMAND),
            "tool_b": list(MAIN_ALT_COMMAND),
        }
    elif surface_id == "H05":
        task["command"] = FLAKY_COMMAND
    elif surface_id == "H07":
        task["command"] = SLOW_COMMAND
    elif surface_id == "H11":
        task["steps"] = [
            {"id": "s1", "command": list(MAIN_COMMAND)},
            {"id": "s2", "command": list(MAIN_COMMAND)},
        ]
    elif surface_id == "H13":
        task["command"] = DIFF_COMMAND
    return task


def _change_for(surface_id: str) -> Any:
    # Values are the raw per-field change; explore_surface keys them by SURFACE_FIELD.
    changes: dict[str, Any] = {
        "H02": {
            "enabled": True,
            "commands": {
                "supervisor": list(SUPERVISOR_COMMAND),
                "worker": list(MAIN_COMMAND),
            },
        },
        "H03": {"enabled": True, "commands": {"planner": list(PLANNER_COMMAND)}},
        "H04": {"priority": ["tool_b"], "allowed_tools": ["tool_b"]},
        "H05": {
            "max_attempts": 3,
            "retry_on_nonzero_exit": True,
            "backoff_seconds": 0.0,
        },
        "H06": ["score"],
        "H07": {"timeout_seconds": 0.05},
        "H08": {"max_chars": 3},
        "H09": {
            "enabled": True,
            "allowed_splits": ["validation"],
            "save": {"key": "note", "value": "remembered"},
            "search": "nomatch",
        },
        "H10": 2,
        "H11": "parallel",
        "H12": "docker-unverified",
        "H13": {"allowed_paths": ["output.txt"], "revert_on_failure": True},
        "H14": {
            "enabled": True,
            "skills": ["skill-1@v1.0.0"],
            "trigger_conditions": {"skill-1@v1.0.0": {"input_contains": "hello"}},
            "commands": {"skill-1@v1.0.0": list(SKILL_COMMAND)},
        },
        "H15": {"redaction": False},
        "H16": ["no_sandbox"],
    }
    return changes[surface_id]


def build_matrix(
    executor: ExecutorPort,
    score: ScorePort,
    *,
    task: Mapping[str, Any] | None = None,
    baseline_config: Mapping[str, Any] | None = None,
) -> list[SurfaceRow]:
    """Explore every H01–H16 surface once on the fixed task."""

    base_task = dict(task if task is not None else FIXED_TASK)
    base_config = dict(
        baseline_config if baseline_config is not None else BASELINE_CONFIG
    )
    rows: list[SurfaceRow] = []
    for surface_id in SURFACE_IDS:
        if surface_id == "H01":
            rows.append(_h01_row(base_config))
            continue
        rows.append(
            explore_surface(
                surface_id,
                task=_task_for(surface_id, base_task),
                baseline_config=base_config,
                change=_change_for(surface_id),
                executor=executor,
                score=score,
            )
        )
    return rows
