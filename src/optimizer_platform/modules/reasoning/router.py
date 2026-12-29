"""Unified deterministic reasoning router (7 modes).

Classifies a task into a reasoning method without model self-selection.
Categories reuse the r13 mode (configs/experiments/thinking/modes.toml) and
the choose-python study groups (results/20261229-choose-python).

The router only classifies and proposes. Enabling a tool stays the caller's
decision: every decision carries ``auto_enabled=False``. Low confidence falls
back to the safe native mode and never forces program execution. When the
required tool is unavailable the router degrades to NATIVE_DEEP, never to
arbitrary host Python.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .budget import BudgetPolicy
from .modes import ReasoningMode
from .tools import ToolAvailability

# r13/choose-python program-side categories: calculation, counting, dates,
# condition gates, step tracing, planning/search, combinatorics, statistics.
PYTHON_SIGNALS = (
    "計算",
    "数え",
    "個数",
    "合計",
    "平均",
    "標準偏差",
    "分散",
    "確率",
    "素数",
    "組合せ",
    "順列",
    "動的計画法",
    "余り",
    "日付",
    "探索",
    "最小値",
    "最大値",
    "照合",
    "列挙",
    "compute",
    "calculate",
    "count",
    "sum",
    "average",
    "mean",
    "standard deviation",
    "variance",
    "probability",
    "prime",
    "combination",
    "permutation",
    "dynamic programming",
    "remainder",
    "date",
    "enumerate",
    "search",
    "minimum",
    "maximum",
    "factorial",
)
# verification-side categories (assert / independent algorithm / invariants).
VERIFY_SIGNALS = (
    "検証",
    "立証",
    "assert",
    "独立アルゴリズム",
    "別アルゴリズム",
    "不変条件",
    "verify",
    "verification",
    "independent algorithm",
    "invariant",
)
# semantic-side categories: explanation, design, judgment, natural language.
SEMANTIC_SIGNALS = (
    "説明",
    "解説",
    "設計",
    "責務",
    "違い",
    "比較",
    "要約",
    "判断",
    "意味",
    "評価",
    "解釈",
    "explain",
    "design",
    "responsibility",
    "difference",
    "summarize",
    "judge",
    "meaning",
    "architecture",
    "trade-off",
    "tradeoff",
)
# filesystem inspection side.
SHELL_SIGNALS = (
    "ファイル",
    "ログ",
    "ディレクトリ",
    "調査",
    "読み取り",
    "一覧",
    "file",
    "log",
    "directory",
    "inspect",
    "read-only",
    "listing",
    "filesystem",
)
# repository / remote side (GitHub MCP or gh).
MCP_SIGNALS = (
    "github",
    "pull request",
    "issue",
    "repository",
    "remote",
    "branch",
    "コミット",
    "プルリク",
)
# recall / experience side.
MEMORY_SIGNALS = (
    "以前",
    "過去",
    "記録",
    "失敗履歴",
    "経験",
    "思い出",
    "previous",
    "history",
    "past failure",
    "experience",
    "recall",
    "remember",
)

SIMPLE_ARITHMETIC = re.compile(r"\d{1,4}\s*[×x*]\s*\d{1,4}")
CONFIDENCE_FLOOR = 0.34


@dataclass(frozen=True)
class RoutingContext:
    availability: ToolAvailability
    token_budget: int | None = None
    time_budget_s: float | None = None


@dataclass(frozen=True)
class RouteDecision:
    mode: ReasoningMode
    confidence: float
    fallback_used: bool
    auto_enabled: bool = False  # the router never enables execution by itself
    model_assisted: bool = False
    budget: int = 0
    signals: dict = field(default_factory=dict)


def _matches(signals: tuple[str, ...], text: str) -> list[str]:
    hits: list[str] = []
    for signal in signals:
        if re.search(r"[a-z]", signal):
            pattern = r"(?<![a-z])" + re.escape(signal.lower()) + r"(?![a-z])"
            found = re.search(pattern, text.lower()) is not None
        else:
            found = signal in text
        if found:
            hits.append(signal)
    return hits


def _required_tool(mode: ReasoningMode) -> str | None:
    """Tool a mode needs; HYBRID leans on python_reason for its numeric side."""
    return {
        ReasoningMode.PYTHON: "python_reason",
        ReasoningMode.SHELL: "shell",
        ReasoningMode.MCP: "mcp",
        ReasoningMode.MEMORY: "memory",
        ReasoningMode.HYBRID: "python_reason",
    }.get(mode)


def _classify(text: str) -> tuple[ReasoningMode, dict, float]:
    """Deterministic classification. Returns (mode, signals, confidence)."""
    py = _matches(PYTHON_SIGNALS, text)
    vf = _matches(VERIFY_SIGNALS, text)
    se = _matches(SEMANTIC_SIGNALS, text)
    sh = _matches(SHELL_SIGNALS, text)
    mc = _matches(MCP_SIGNALS, text)
    me = _matches(MEMORY_SIGNALS, text)
    signals = {
        "python": py,
        "verify": vf,
        "semantic": se,
        "shell": sh,
        "mcp": mc,
        "memory": me,
    }

    if SIMPLE_ARITHMETIC.search(text) and len(text) <= 60:
        return ReasoningMode.NATIVE_SIMPLE, signals, 0.9

    # Count active categories. A task mixing computation with semantics or
    # verification is HYBRID; a single-category task takes that category.
    active = {
        "python": len(py),
        "shell": len(sh),
        "mcp": len(mc),
        "memory": len(me),
        "semantic": len(se) + len(vf),
    }
    nonzero = {k: v for k, v in active.items() if v > 0}
    total = sum(active.values())
    if total == 0:
        return ReasoningMode.NATIVE_DEEP, signals, 0.0

    if len(nonzero) >= 2:
        # Mixed task -> HYBRID (computation + semantics/verification).
        return ReasoningMode.HYBRID, signals, max(nonzero.values()) / (total + 1)

    only = next(iter(nonzero))
    if only == "semantic":
        return ReasoningMode.NATIVE_DEEP, signals, active["semantic"] / (total + 1)
    return ReasoningMode(only.upper()), signals, active[only] / (total + 1)


def route(text: str, context: RoutingContext | None = None) -> RouteDecision:
    """Classify `text` deterministically. Safe fallback: NATIVE_DEEP."""
    if context is None:
        context = RoutingContext(availability=ToolAvailability())
    mode, signals, confidence = _classify(text)

    # Tool availability gate: if the required tool is missing, degrade to native.
    required = _required_tool(mode)
    if required and not getattr(context.availability, required, False):
        policy = BudgetPolicy()
        return RouteDecision(
            mode=ReasoningMode.NATIVE_DEEP,
            confidence=confidence,
            fallback_used=True,
            auto_enabled=False,
            model_assisted=False,
            budget=policy.initial(ReasoningMode.NATIVE_DEEP, context.token_budget),
            signals=signals,
        )

    # Ambiguous: below confidence floor -> model-assisted, safe native fallback.
    model_assisted = confidence < CONFIDENCE_FLOOR
    if model_assisted:
        mode = ReasoningMode.NATIVE_DEEP

    policy = BudgetPolicy()
    return RouteDecision(
        mode=mode,
        confidence=confidence,
        fallback_used=model_assisted,
        auto_enabled=False,
        model_assisted=model_assisted,
        budget=policy.initial(mode, context.token_budget),
        signals=signals,
    )
