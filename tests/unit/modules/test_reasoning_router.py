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
