"""Goal-run controller: completion is decided by checks, recovery and budgets are bounded."""

import pytest

from optimizer_platform.modules.operations.goal_run import (
    Criterion,
    Decision,
    GoalRun,
    TurnOutcome,
    drive,
    make_turn,
)


class Checks:
    def __init__(self, **passed):
        self.passed = dict(passed)

    def criterion(self, name):
        return Criterion(name, lambda: self.passed.get(name, False))


def _run(checks, **kwargs):
    return GoalRun(
        goal="make the tests pass",
        criteria=(checks.criterion("tests"), checks.criterion("lint")),
        **kwargs,
    )


def test_agent_saying_done_does_not_complete_the_run():
    checks = Checks(tests=False)
    run = _run(checks)
    assert (
        run.record_turn(TurnOutcome(progressed=True), agent_says_done=True)
        is Decision.CONTINUE
    )
    assert run.unmet() == ("tests", "lint")


def test_run_completes_only_when_every_check_passes():
    checks = Checks(tests=True)
    run = _run(checks)
    assert run.record_turn(TurnOutcome(progressed=True)) is Decision.CONTINUE
    checks.passed["lint"] = True
    assert run.record_turn(TurnOutcome(progressed=True)) is Decision.COMPLETE
    assert run.unmet() == ()


def test_progress_resets_the_no_progress_count():
    run = _run(Checks())
    run.record_turn(TurnOutcome(progressed=False))
    run.record_turn(TurnOutcome(progressed=True))
    assert run.record_turn(TurnOutcome(progressed=False)) is Decision.CONTINUE
    assert run.recoveries == 0


def test_two_no_progress_turns_trigger_a_narrower_recovery_not_a_stop():
    run = _run(Checks(), max_no_progress=2)
    run.record_turn(TurnOutcome(progressed=False, failed=True))
    assert (
        run.record_turn(TurnOutcome(progressed=False, failed=True)) is Decision.CONTINUE
    )
    assert run.recoveries == 1
    assert "smaller" in run.continuation_prompt()


def test_recovery_limit_stops_with_a_reason():
    run = _run(Checks(), max_no_progress=1, max_recoveries=2)
    assert run.record_turn(TurnOutcome(progressed=False)) is Decision.CONTINUE
    assert run.record_turn(TurnOutcome(progressed=False)) is Decision.CONTINUE
    assert run.record_turn(TurnOutcome(progressed=False)) is Decision.STOP_NO_PROGRESS


def test_turn_budget_stops_the_run():
    run = _run(Checks(), max_turns=2)
    assert run.record_turn(TurnOutcome(progressed=True)) is Decision.CONTINUE
    assert run.record_turn(TurnOutcome(progressed=True)) is Decision.STOP_BUDGET


def test_permission_request_asks_once_and_is_not_completion():
    checks = Checks(tests=True, lint=True)
    run = _run(checks)
    assert (
        run.record_turn(TurnOutcome(progressed=True, needs_permission=True))
        is Decision.ASK_PERMISSION
    )
    assert run.history[-1][1] is Decision.ASK_PERMISSION


def test_failures_are_retried_rather_than_asked_about():
    run = _run(Checks())
    assert (
        run.record_turn(TurnOutcome(progressed=False, failed=True)) is Decision.CONTINUE
    )


def test_continuation_prompt_names_unmet_checks():
    prompt = _run(Checks(tests=True)).continuation_prompt()
    assert "Unmet checks: lint" in prompt
    assert "Unmet checks: tests" not in prompt
    assert "make the tests pass" in prompt


@pytest.mark.parametrize(
    "kwargs",
    [{"max_turns": 0}, {"max_no_progress": 0}, {"max_recoveries": -1}],
)
def test_invalid_limits_are_rejected(kwargs):
    with pytest.raises(ValueError):
        _run(Checks(), **kwargs)


def test_goal_without_checks_is_rejected():
    with pytest.raises(ValueError):
        GoalRun(goal="x", criteria=())


def test_drive_keeps_going_until_checks_pass_even_if_the_agent_stops_early():
    checks = Checks()
    calls = []

    def agent(prompt):
        calls.append(prompt)
        if len(calls) == 3:
            checks.passed["tests"] = True
            checks.passed["lint"] = True
        return TurnOutcome(progressed=True)

    final = drive(_run(checks), agent)
    assert final is Decision.COMPLETE
    assert len(calls) == 3
    assert all("tests" in p or "lint" in p for p in calls)


def test_drive_stops_at_the_budget_instead_of_looping_forever():
    final = drive(
        _run(Checks(), max_turns=4), lambda prompt: TurnOutcome(progressed=True)
    )
    assert final is Decision.STOP_BUDGET


def test_drive_returns_a_permission_question_to_the_operator():
    final = drive(
        _run(Checks()),
        lambda prompt: TurnOutcome(progressed=True, needs_permission=True),
    )
    assert final is Decision.ASK_PERMISSION


def test_turn_progress_comes_from_state_change_not_reply_text():
    states = iter(["a", "a", "a", "b"])  # two reads per turn: before and after
    replies = []
    turn = make_turn(
        lambda prompt: replies.append(prompt) or "done, everything works",
        lambda: next(states),
    )
    assert turn("p1").progressed is False  # state unchanged, despite a confident reply
    assert turn("p2").progressed is True  # state changed


def test_a_failed_send_is_a_failed_turn_not_a_stop():
    def boom(prompt):
        raise ConnectionError("server down")

    turn = make_turn(boom, lambda: "same")
    outcome = turn("p")
    assert outcome.failed is True and outcome.progressed is False


def test_permission_marker_in_reply_is_surfaced():
    from optimizer_platform.modules.operations.approval_ledger import ApprovalLedger
    from pathlib import Path as _P
    led = ApprovalLedger(_P("/nonexistent-ledger.json"))  # no approval entry
    turn = make_turn(lambda prompt: "NEED_PERMISSION: push to remote", lambda: "same",
                     ledger=led, operation="push", scope="remote", target_sha="sha1")
    assert turn("p").needs_permission is True
    # without a ledger, body text alone never decides approval (§3 T04)
    turn2 = make_turn(lambda prompt: "NEED_PERMISSION: push to remote", lambda: "same")
    assert turn2("p").needs_permission is False
