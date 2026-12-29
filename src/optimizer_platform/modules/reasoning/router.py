"""Deterministic reasoning-mode router.

Classifies a task into a reasoning mode without model self-selection.
Categories reuse the r13 mode (configs/experiments/thinking/modes.toml)
and the choose-python study groups (results/20261229-choose-python:
calc/dates/gate/trace/plan -> program, insight/logic -> think).

The router only classifies. Enabling Python execution stays the caller's
decision: auto-enabling unverified features in production is forbidden,
so every decision carries ``auto_enabled=False``. Low confidence falls
back to the safe native mode and never forces program execution.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum

# r13/choose-python program-side categories: calculation, counting, dates,
# condition gates, step tracing, planning/search, combinatorics, statistics.
PYTHON_SIGNALS = (
    "計算", "数え", "個数", "合計", "平均", "標準偏差", "分散", "確率", "素数",
    "組合せ", "順列", "動的計画法", "余り", "日付", "探索", "最小値", "最大値",
    "照合", "列挙",
    "compute", "calculate", "count", "sum", "average", "mean", "standard deviation",
    "variance", "probability", "prime", "combination", "permutation",
    "dynamic programming", "remainder", "date", "enumerate", "search",
    "minimum", "maximum", "factorial",
)
# verification-side categories (Task 4: assert / independent algorithm / invariants)
VERIFY_SIGNALS = (
    "検証", "立証", "assert", "独立アルゴリズム", "別アルゴリズム", "不変条件",
    "verify", "verification", "independent algorithm", "invariant",
)
# semantic-side categories: explanation, design, judgment, natural language.
SEMANTIC_SIGNALS = (
    "説明", "解説", "設計", "責務", "違い", "比較", "要約", "判断", "意味",
    "評価", "解釈",
    "explain", "design", "responsibility", "difference", "summarize",
    "judge", "meaning", "architecture", "trade-off", "tradeoff",
)

SIMPLE_ARITHMETIC = re.compile(r"\d{1,4}\s*[×x*]\s*\d{1,4}")
CONFIDENCE_FLOOR = 0.34


class ReasoningMode(str, Enum):
    SIMPLE_NATIVE = "SIMPLE_NATIVE"
    COMPLEX_NATIVE = "COMPLEX_NATIVE"
    PYTHON_FIRST = "PYTHON_FIRST"
    PYTHON_ASSISTED = "PYTHON_ASSISTED"
    HYBRID = "HYBRID"


@dataclass(frozen=True)
class RouteDecision:
    mode: ReasoningMode
    confidence: float
    fallback_used: bool
    auto_enabled: bool = False  # the router never enables execution by itself
    signals: dict[str, list[str]] = field(default_factory=dict)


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


def route(text: str) -> RouteDecision:
    """Classify `text` deterministically. Safe fallback: COMPLEX_NATIVE."""
    if SIMPLE_ARITHMETIC.search(text) and len(text) <= 60:
        return RouteDecision(
            mode=ReasoningMode.SIMPLE_NATIVE,
            confidence=0.9,
            fallback_used=False,
            signals={"arithmetic": ["small multiplication"]},
        )
    py = _matches(PYTHON_SIGNALS, text)
    vf = _matches(VERIFY_SIGNALS, text)
    se = _matches(SEMANTIC_SIGNALS, text)
    signals = {"python": py, "verify": vf, "semantic": se}
    total = len(py) + len(vf) + len(se)
    if total == 0:
        return RouteDecision(
            mode=ReasoningMode.COMPLEX_NATIVE,
            confidence=0.0,
            fallback_used=True,
            signals=signals,
        )
    winner = max(len(py), len(vf), len(se))
    confidence = winner / (total + 1)
    if confidence < CONFIDENCE_FLOOR:
        return RouteDecision(
            mode=ReasoningMode.COMPLEX_NATIVE,
            confidence=confidence,
            fallback_used=True,
            signals=signals,
        )
    if py and vf:
        mode = ReasoningMode.PYTHON_ASSISTED
    elif py and se:
        mode = ReasoningMode.HYBRID
    elif py:
        mode = ReasoningMode.PYTHON_FIRST
    elif se:
        mode = ReasoningMode.COMPLEX_NATIVE
    else:
        # verification wording without computation or semantics: stay native.
        mode = ReasoningMode.COMPLEX_NATIVE
    return RouteDecision(mode=mode, confidence=confidence, fallback_used=False, signals=signals)
