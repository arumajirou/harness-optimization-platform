"""Execution domain exports.

The canonical DTOs live in ``contracts.execution``.  External and fake runners
are implementations of the HarnessRunner port and live in integrations or
bootstrap, not in this domain module.
"""

from optimizer_platform.contracts.execution import (
    COST_CATEGORIES,
    CostBreakdown,
    ExecutionRequest,
    ExecutionResult,
)

__all__ = ["COST_CATEGORIES", "CostBreakdown", "ExecutionRequest", "ExecutionResult"]
