"""Adapter integration: actual routing, budget selection, tool invocation,
permission enforcement and bounded recovery, with the single-budget-controller
guard on the OpenCode plugin source."""

import json
from pathlib import Path

import pytest

from optimizer_platform.interfaces.cli.reasoning_router import main as cli_main
from optimizer_platform.modules.reasoning.execution import (
    BoundedRecoveryExecutor,
    ExecutionBlocked,
)
from optimizer_platform.modules.reasoning.memory import RoutingMemory, RoutingRecord
from optimizer_platform.modules.reasoning.modes import ReasoningMode
from optimizer_platform.modules.reasoning.recovery import RecoveryAction
from optimizer_platform.modules.reasoning.router import RoutingContext, route
from optimizer_platform.modules.reasoning.tools import ToolAvailability

PLUGIN = Path(
    "src/optimizer_platform/integrations/harnesses/opencode_reasoning_adapter/plugin.js"
)


def test_plugin_keeps_single_budget_controller():
    source = PLUGIN.read_text(encoding="utf-8")
    # The thinking-depth plugin owns reasoning_budget_tokens; the adapter must
    # never write it (exactly one effective thinking-budget controller).
    assert "reasoning_budget_tokens" not in source
    assert 'ctx.session.hook("context"' in source
    assert "reasoning_router" in source


def test_cli_emits_decision_json(capsys):
    code = cli_main(
        ["--text", "1から100までの素数を数えよ", "--available", "python_reason"]
    )
    out = json.loads(capsys.readouterr().out)
    assert code == 0
    assert out["mode"] == "PYTHON"
    assert out["auto_enabled"] is False
    assert out["required_tools"] == ["python_reason"]


def test_cli_fail_closed_without_availability(capsys):
    cli_main(["--text", "1から100までの素数を数えよ"])
    out = json.loads(capsys.readouterr().out)
    assert out["mode"] == "NATIVE_DEEP"
    assert out["fallback_used"] is True


def test_end_to_end_routing_budget_tool_and_recovery(tmp_path):
    availability = ToolAvailability(
        python_reason=True, shell=False, mcp=False, memory=True
    )
    memory = RoutingMemory(db_path=tmp_path / "state" / "routing.sqlite")
    context = RoutingContext(
        availability=availability,
        token_budget=2048,
        time_budget_s=30.0,
        memory=memory,
    )
    text = "合計を計算し、その結果の意味を説明せよ"

    decision = route(text, context)
    assert decision.mode is ReasoningMode.HYBRID
    assert decision.required_tools == ("python_reason",)
    assert decision.budget == 2048  # min(HYBRID 4096, clamp(remaining 2048))

    executor = BoundedRecoveryExecutor(availability)
    calls: list[int] = []

    def flaky() -> str:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("transient")
        return "42"

    result = executor.run("python_reason", {"expr": "sum(range(100))"}, flaky)
    assert result.ok
    assert result.attempts == 2

    # Permission enforcement: an unavailable tool is never executed.
    with pytest.raises(ExecutionBlocked):
        executor.run("shell", {}, lambda: "must not run")
    assert len(calls) == 2  # the refused tool added no execution

    # Bounded recovery at the execution layer: two identical failures stop.
    def always() -> str:
        raise RuntimeError("same")

    stuck = BoundedRecoveryExecutor(availability)
    stuck_result = stuck.run("memory", {}, always)
    assert not stuck_result.ok
    assert stuck_result.stopped is RecoveryAction.STOP_IDENTICAL

    # Verified historical performance feeds the next routing decision.
    memory.record(
        RoutingRecord(
            task_category="python",
            method="PYTHON",
            initial_budget=1024,
            final_budget=1024,
            tokens_used=1,
            tool_calls=1,
            tool_failures=0,
            seconds=0.1,
            verified=True,
            model_revision="r",
            engine_config="c",
        )
    )
    decision2 = route(text, context)
    assert decision2.history_applied
    assert decision2.budget <= 1024
