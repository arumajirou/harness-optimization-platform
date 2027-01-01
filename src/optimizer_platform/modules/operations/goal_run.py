"""Goal-run controller: keep working toward a goal until its checks pass.

Rules from docs/implementation/EXECUTION_POLICY.md:
- A reply is not completion.  The run completes only when every criterion's
  check passes, however the agent describes its own work.
- Turns without progress are counted.  Two in a row trigger a narrower
  continuation instead of a stop; a bounded number of recoveries is allowed.
- Turn budgets are enforced, so the run cannot continue forever.
- Operators are asked only for steps that need permission.  Failures are
  retried, not turned into questions.

The controller has no SDK or network dependency.  The agent turn is injected.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Callable


class Decision(str, Enum):
    CONTINUE = "CONTINUE"
    COMPLETE = "COMPLETE"
    STOP_BUDGET = "STOP_BUDGET"
    STOP_NO_PROGRESS = "STOP_NO_PROGRESS"
    STOP_CANCELLED = "STOP_CANCELLED"
    ASK_PERMISSION = "ASK_PERMISSION"


@dataclass(frozen=True)
class Criterion:
    name: str
    passed: Callable[[], bool]


@dataclass(frozen=True)
class TurnOutcome:
    progressed: bool
    failed: bool = False
    needs_permission: bool = False
    # §5.1 structured termination contract.  Provider metadata that is not
    # mapped stays UNKNOWN; stop reasons are never guessed from body text.
    finish_reason: str = "UNKNOWN"


@dataclass
class GoalRun:
    goal: str
    criteria: tuple[Criterion, ...]
    max_turns: int = 200
    max_no_progress: int = 2
    max_recoveries: int = 3
    turns: int = 0
    no_progress: int = 0
    recoveries: int = 0
    recovering: bool = False
    last_finish_reason: str = "UNKNOWN"
    history: list[tuple[int, Decision, tuple[str, ...]]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.criteria = tuple(self.criteria)
        if not self.criteria:
            raise ValueError("a goal needs at least one check")
        if self.max_turns < 1 or self.max_no_progress < 1 or self.max_recoveries < 0:
            raise ValueError("max_turns and max_no_progress must be positive; max_recoveries non-negative")

    def unmet(self) -> tuple[str, ...]:
        """Names of checks that do not pass right now.  Evaluated fresh on every call."""

        return tuple(criterion.name for criterion in self.criteria if not criterion.passed())

    def record_turn(self, outcome: TurnOutcome, agent_says_done: bool = False) -> Decision:
        # agent_says_done is recorded for the log only; it never completes a run.
        self.turns += 1
        self.last_finish_reason = outcome.finish_reason
        decision = self._decide(outcome)
        self.history.append((self.turns, decision, self.unmet()))
        return decision

    def _decide(self, outcome: TurnOutcome) -> Decision:
        if outcome.needs_permission:
            return Decision.ASK_PERMISSION
        if outcome.finish_reason == "CANCELLED":
            return Decision.STOP_CANCELLED
        if not self.unmet():
            return Decision.COMPLETE
        if self.turns >= self.max_turns:
            return Decision.STOP_BUDGET
        self.no_progress = 0 if outcome.progressed else self.no_progress + 1
        if self.no_progress < self.max_no_progress:
            self.recovering = False
            return Decision.CONTINUE
        if self.recoveries >= self.max_recoveries:
            return Decision.STOP_NO_PROGRESS
        self.recoveries += 1
        self.no_progress = 0
        self.recovering = True
        return Decision.CONTINUE

    def continuation_prompt(self) -> str:
        unmet = self.unmet()
        lines = [f"Goal: {self.goal}", "Unmet checks: " + (", ".join(unmet) or "none")]
        if self.recovering:
            lines.append(
                "The last turns made no progress. Choose one smaller step that changes a file "
                "or runs a check, do it, and report the result."
            )
        else:
            lines.append("Continue until every check passes. Do not stop to ask unless a step needs permission.")
        return "\n".join(lines)


def drive(run: GoalRun, agent_turn: Callable[[str], TurnOutcome]) -> Decision:
    """Run turns until a decision other than CONTINUE, without asking in between."""

    prompt = run.continuation_prompt()
    while True:
        decision = run.record_turn(agent_turn(prompt))
        if decision is not Decision.CONTINUE:
            return decision
        prompt = run.continuation_prompt()


PERMISSION_MARKER = "NEED_PERMISSION:"


def make_turn(
    send: Callable[[str], str],
    snapshot: Callable[[], str],
    ledger: object | None = None,
    operation: str = "",
    scope: str = "",
    target_sha: str = "",
) -> Callable[[str], TurnOutcome]:
    """Adapt one agent session into a turn for drive().

    send: sends a prompt to the agent session and returns its reply (transport injected).
    snapshot: returns a fingerprint of the work state (e.g. the repository's git status and HEAD).
    Progress is the change of that fingerprint.  The reply text never counts as progress.
    A failed send is reported as a failed turn so that drive() retries instead of stopping.
    When a ledger is given, permission decisions come from the ledger (operation+scope+sha,
    §5.1) and body-text markers are ignored.
    """

    def turn(prompt: str) -> TurnOutcome:
        before = snapshot()
        try:
            reply = send(prompt)
        except Exception:  # noqa: BLE001 - any transport failure is a retryable turn
            return TurnOutcome(progressed=False, failed=True, finish_reason="TRANSPORT_ERROR")
        finish_reason = "UNKNOWN"
        if isinstance(reply, dict):
            finish_reason = str(reply.get("finish_reason", "UNKNOWN"))
        if ledger is not None:
            needs_permission = not ledger.authorized(operation, scope, target_sha)  # type: ignore[attr-defined]
        else:
            needs_permission = False  # §3: body text alone never decides approval
        return TurnOutcome(
            progressed=snapshot() != before,
            needs_permission=needs_permission,
            finish_reason=finish_reason,
        )

    return turn
