"""Plugin source guard for the reasoning adapter (execution-integration design).

The adapter may write reasoning_budget_tokens only in budgetWriter="own" mode,
which setup() refuses while the thinking-depth plugin exists (single-writer
rule). The default mode is "defer": thinking-depth stays the effective
thinking-budget writer and the adapter only records the proposed budget.
"""

from pathlib import Path

PLUGIN = Path(
    "src/optimizer_platform/integrations/harnesses/opencode_reasoning_adapter/plugin.js"
)


def test_plugin_defers_budget_by_default_and_guards_single_writer():
    source = PLUGIN.read_text(encoding="utf-8")
    # Default mode defers to the live thinking-depth controller.
    assert 'options.budgetWriter ?? "defer"' in source
    # "own" mode is refused at setup while thinking-depth is installed.
    assert "budgetWriter=own refused" in source
    # Real execution integration surface, not observation-only logging.
    assert 'ctx.session.hook("context"' in source
    assert 'ctx.tool.hook("execute.before"' in source
    assert 'ctx.tool.hook("execute.after"' in source
    # Fail-closed on unsupported runtime API.
    assert "unsupported OpenCode runtime API" in source
    # No host-Python fallback: only the pinned CLI module is spawned.
    assert "optimizer_platform.interfaces.cli.reasoning_router" in source


def test_plugin_records_execution_telemetry():
    source = PLUGIN.read_text(encoding="utf-8")
    for field in (
        "proposed_budget",
        "applied_budget",
        "latency_ms",
        "repairs",
        "identical",
        "cache_hit",
    ):
        assert field in source, field
