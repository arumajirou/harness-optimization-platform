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
from collections.abc import Callable
from dataclasses import dataclass, field

from .budget import BudgetPolicy
from .memory import RoutingMemory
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
# Below this remaining time an isolated python_reason round trip is not worth
# starting; the task degrades deterministically instead (choose-python: the
# isolated runner needs seconds of startup before the first result).
TIME_BUDGET_FLOOR_S = 5.0
# Active signal category -> tool the category needs. Semantic/verify work is
# native reasoning and needs no tool.
_CATEGORY_TO_TOOL = {
    "python": "python_reason",
    "shell": "shell",
    "mcp": "mcp",
    "memory": "memory",
}


@dataclass(frozen=True)
class RoutingContext:
    availability: ToolAvailability
    token_budget: int | None = None
    time_budget_s: float | None = None
    classifier: Callable[[str], str | None] | None = None
    memory: RoutingMemory | None = None


@dataclass(frozen=True)
class RouteDecision:
    mode: ReasoningMode
    confidence: float
    fallback_used: bool
    auto_enabled: bool = False  # the router never enables execution by itself
    model_assisted: bool = False
    budget: int = 0
    signals: dict = field(default_factory=dict)
    required_tools: tuple[str, ...] = ()
    history_applied: bool = False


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


def _required_tools_for(mode: ReasoningMode, signals: dict) -> tuple[str, ...]:
    """Tools the routed mode actually needs, derived from the active signal
    categories. HYBRID is the union of its categories: a shell+mcp hybrid
    never requires python_reason, and a computation+semantic hybrid does."""
    if mode in (ReasoningMode.NATIVE_SIMPLE, ReasoningMode.NATIVE_DEEP):
        return ()
    if mode is ReasoningMode.HYBRID:
        return tuple(
            _CATEGORY_TO_TOOL[cat]
            for cat in ("python", "shell", "mcp", "memory")
            if signals.get(cat)
        )
    tool = _CATEGORY_TO_TOOL.get(mode.value.lower())
    return (tool,) if tool else ()


def _dominant_category(signals: dict) -> str | None:
    best: str | None = None
    best_count = 0
    for cat in ("python", "shell", "mcp", "memory", "semantic"):
        count = len(signals.get(cat) or [])
        if count > best_count:
            best, best_count = cat, count
    return best


def route(text: str, context: RoutingContext | None = None) -> RouteDecision:
    """Classify `text` deterministically. Safe fallback: NATIVE_DEEP.

    Semantics:
    - `model_assisted` marks a decision whose confidence fell below the floor.
      Without a classifier the resolution is the deterministic NATIVE_DEEP
      fallback; with a classifier the model verdict is honoured only when it
      names a valid mode. The router itself never calls a model.
    - Every missing required tool degrades to NATIVE_DEEP, never to host
      Python or any other arbitrary execution.
    - A remaining time budget below TIME_BUDGET_FLOOR_S skips the isolated
      python_reason round trip deterministically.
    - Verified routing history (RoutingMemory.promotable) caps the proposed
      budget; unverified history is never applied.
    """
    if context is None:
        context = RoutingContext(availability=ToolAvailability())
    mode, signals, confidence = _classify(text)

    model_assisted = confidence < CONFIDENCE_FLOOR
    fallback_used = False
    if model_assisted:
        verdict_mode: ReasoningMode | None = None
        if context.classifier is not None:
            verdict = context.classifier(text)
            try:
                verdict_mode = ReasoningMode(verdict) if verdict else None
            except ValueError:
                verdict_mode = None
        if verdict_mode is not None:
            mode = verdict_mode
        else:
            mode = ReasoningMode.NATIVE_DEEP
            fallback_used = True

    required = _required_tools_for(mode, signals)
    missing = [
        tool for tool in required if not getattr(context.availability, tool, False)
    ]
    time_too_small = (
        mode not in (ReasoningMode.NATIVE_SIMPLE, ReasoningMode.NATIVE_DEEP)
        and "python_reason" in required
        and context.time_budget_s is not None
        and context.time_budget_s < TIME_BUDGET_FLOOR_S
    )
    if missing or time_too_small:
        mode = ReasoningMode.NATIVE_DEEP
        required = ()
        fallback_used = True

    history_applied = False
    historical_budget = 0
    if context.memory is not None:
        category = _dominant_category(signals)
        if category is not None:
            record = context.memory.promotable(category)
            if record is not None:
                history_applied = True
                historical_budget = record.initial_budget

    policy = BudgetPolicy()
    budget = policy.initial(mode, context.token_budget)
    if history_applied and historical_budget > 0:
        budget = min(budget, historical_budget)

    return RouteDecision(
        mode=mode,
        confidence=confidence,
        fallback_used=fallback_used,
        auto_enabled=False,
        model_assisted=model_assisted,
        budget=budget,
        signals=signals,
        required_tools=required,
        history_applied=history_applied,
    )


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
