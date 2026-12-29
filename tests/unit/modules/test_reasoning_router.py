"""Unified 7-mode router: classification, tool filtering, model-assisted fallback."""

from optimizer_platform.modules.reasoning.router import (
    ReasoningMode,
    RoutingContext,
    route,
)
from optimizer_platform.modules.reasoning.tools import ToolAvailability

FULL = ToolAvailability(python_reason=True, shell=True, mcp=True, memory=True)
NONE = ToolAvailability(python_reason=False, shell=False, mcp=False, memory=False)


def ctx(**kw):
    base = {"availability": FULL, "token_budget": None, "time_budget_s": None}
    base.update(kw)
    return RoutingContext(**base)


def test_simple_arithmetic_is_native_simple():
    r = route("17 × 23 を計算してください", ctx())
    assert r.mode is ReasoningMode.NATIVE_SIMPLE
    assert not r.fallback_used


def test_computation_is_python():
    r = route("1から100000までの素数の個数と合計を計算し、標準偏差も求めよ", ctx())
    assert r.mode is ReasoningMode.PYTHON


def test_semantic_explanation_is_native_deep():
    r = route("Protocolと抽象基底クラスの違いを説明せよ", ctx())
    assert r.mode is ReasoningMode.NATIVE_DEEP


def test_filesystem_inspection_is_shell():
    r = route("ログファイルとディレクトリ構造を調査して読み取りで確認せよ", ctx())
    assert r.mode is ReasoningMode.SHELL


def test_github_repository_query_is_mcp():
    r = route("GitHubのPull RequestとIssueの情報を取得せよ", ctx())
    assert r.mode is ReasoningMode.MCP


def test_recall_previous_failure_is_memory():
    r = route("以前の実装で同じ失敗が起きた記録を確認せよ", ctx())
    assert r.mode is ReasoningMode.MEMORY


def test_computation_plus_explanation_is_hybrid():
    r = route("合計を計算し、その結果の意味を説明せよ", ctx())
    assert r.mode is ReasoningMode.HYBRID


def test_python_unavailable_falls_back_to_native_deep():
    r = route("1から100000までの素数の個数を計算せよ", ctx(availability=NONE))
    assert r.mode is ReasoningMode.NATIVE_DEEP
    assert r.fallback_used


def test_shell_unavailable_falls_back():
    r = route("ログファイルを調査せよ", ctx(availability=NONE))
    assert r.mode in (ReasoningMode.NATIVE_DEEP, ReasoningMode.NATIVE_SIMPLE)
    assert r.fallback_used


def test_ambiguous_task_is_model_assisted():
    r = route("これについて", ctx())
    assert r.model_assisted
    assert r.mode is ReasoningMode.NATIVE_DEEP  # safe fallback
    assert r.fallback_used


def test_router_never_enables_execution_by_itself():
    r = route("1から100までの素数を数えよ", ctx())
    assert r.mode is ReasoningMode.PYTHON
    assert r.auto_enabled is False


def test_never_forces_python_for_semantic_task():
    r = route("設計の責務分担を説明せよ", ctx())
    assert r.mode is not ReasoningMode.PYTHON


def test_budget_proposed_per_mode():
    r = route("17 × 23", ctx())
    assert r.budget == 512
    r2 = route("設計を説明せよ", ctx())
    assert r2.budget == 12272


# --- HYBRID required tools follow the active categories, never a fixed Python ---


def test_shell_plus_mcp_hybrid_does_not_require_python():
    availability = ToolAvailability(
        python_reason=False, shell=True, mcp=True, memory=False
    )
    r = route(
        "ログファイルとGitHubのPull Requestを調査せよ", ctx(availability=availability)
    )
    assert r.mode is ReasoningMode.HYBRID
    assert not r.fallback_used
    assert set(r.required_tools) == {"shell", "mcp"}


def test_python_plus_semantic_hybrid_requires_python_reason():
    availability = ToolAvailability(
        python_reason=True, shell=False, mcp=False, memory=False
    )
    r = route("合計を計算し、その結果の意味を説明せよ", ctx(availability=availability))
    assert r.mode is ReasoningMode.HYBRID
    assert r.required_tools == ("python_reason",)


def test_hybrid_missing_python_degrades_to_native_deep():
    availability = ToolAvailability(
        python_reason=False, shell=True, mcp=True, memory=False
    )
    r = route("合計を計算し、その結果の意味を説明せよ", ctx(availability=availability))
    assert r.mode is ReasoningMode.NATIVE_DEEP
    assert r.fallback_used


# --- Remaining time and token budgets shape the routing decision ---


def test_tiny_time_budget_avoids_isolated_python_roundtrip():
    r = route("1から100000までの素数の個数を計算せよ", ctx(time_budget_s=2.0))
    assert r.mode is not ReasoningMode.PYTHON
    assert r.fallback_used


def test_generous_time_budget_keeps_python():
    r = route("1から100000までの素数の個数を計算せよ", ctx(time_budget_s=60.0))
    assert r.mode is ReasoningMode.PYTHON
    assert not r.fallback_used


# --- Model-assisted classification: optional classifier, deterministic default ---


def test_model_classifier_resolves_ambiguous_task():
    seen: list[str] = []

    def classifier(text: str) -> str | None:
        seen.append(text)
        return "PYTHON"

    r = route("これについて", ctx(classifier=classifier))
    assert seen
    assert r.mode is ReasoningMode.PYTHON
    assert r.model_assisted
    assert not r.fallback_used


def test_classifier_result_respects_tool_availability():
    availability = ToolAvailability(python_reason=False)
    r = route(
        "これについて",
        ctx(availability=availability, classifier=lambda _text: "PYTHON"),
    )
    assert r.mode is ReasoningMode.NATIVE_DEEP
    assert r.fallback_used


def test_classifier_none_keeps_deterministic_fallback():
    r = route("これについて", ctx(classifier=lambda _text: None))
    assert r.mode is ReasoningMode.NATIVE_DEEP
    assert r.fallback_used


# --- Verified historical performance connects to routing policy ---


def _recorded_memory(tmp_path, verified: bool):
    from optimizer_platform.modules.reasoning.memory import RoutingMemory, RoutingRecord

    mem = RoutingMemory(tmp_path / "routing.sqlite")
    mem.record(
        RoutingRecord(
            task_category="python",
            method="PYTHON",
            initial_budget=1024,
            final_budget=1024,
            tokens_used=10,
            tool_calls=1,
            tool_failures=0,
            seconds=1.0,
            verified=verified,
            model_revision="r1",
            engine_config="cfg",
        )
    )
    return mem


def test_verified_history_is_applied_to_routing(tmp_path):
    r = route(
        "1から100までの素数を数えよ", ctx(memory=_recorded_memory(tmp_path, True))
    )
    assert r.history_applied


def test_unverified_history_is_never_applied(tmp_path):
    r = route(
        "1から100までの素数を数えよ", ctx(memory=_recorded_memory(tmp_path, False))
    )
    assert not r.history_applied
