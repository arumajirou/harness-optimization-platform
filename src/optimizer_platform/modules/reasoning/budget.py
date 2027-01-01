"""Adaptive thinking budget policy.

Candidates and the difficulty map are a proposal layer. The thinking-depth
plugin state machine remains the live controller for subsequent turns; this
policy only proposes the initial budget and the escalation/de-escalation
rules, and never claims to override the plugin (overrides_plugin=False).
"""

from __future__ import annotations

from dataclasses import dataclass

from .modes import ReasoningMode

CANDIDATES = [512, 1024, 2048, 4096, 8192, 12272]

# Initial budget per reasoning mode (proposal only, not production config).
_DIFFICULTY_MAP: dict[ReasoningMode, int] = {
    ReasoningMode.NATIVE_SIMPLE: 512,
    ReasoningMode.PYTHON: 1024,
    ReasoningMode.SHELL: 1024,
    ReasoningMode.MCP: 1024,
    ReasoningMode.MEMORY: 512,
    ReasoningMode.HYBRID: 4096,
    ReasoningMode.NATIVE_DEEP: 12272,
}


def difficulty_map() -> dict[ReasoningMode, int]:
    return dict(_DIFFICULTY_MAP)


def _clamp_to_candidates(value: int) -> int:
    """Largest candidate <= value, or the smallest candidate if value < min."""
    below = [c for c in CANDIDATES if c <= value]
    if not below:
        return CANDIDATES[0]
    return max(below)


@dataclass(frozen=True)
class BudgetPolicy:
    overrides_plugin: bool = False  # never conflicts with thinking-depth plugin

    def initial(self, mode: ReasoningMode, remaining_tokens: int | None = None) -> int:
        budget = _DIFFICULTY_MAP[mode]
        if remaining_tokens is not None:
            budget = min(budget, _clamp_to_candidates(remaining_tokens))
        return budget

    def escalate(self, budget: int) -> int:
        """Next higher candidate after a failure; capped at the top."""
        for c in CANDIDATES:
            if c > budget:
                return c
        return CANDIDATES[-1]

    def deescalate(self, budget: int) -> int:
        """Next lower candidate after success; floored at the bottom."""
        lower = [c for c in CANDIDATES if c < budget]
        if not lower:
            return CANDIDATES[0]
        return max(lower)
