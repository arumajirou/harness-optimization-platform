"""Tool availability and permission model for the reasoning router.

The router selects a reasoning method only when the required tool is
available and permitted. It never grants unrestricted ctx_execute and
never falls back to arbitrary host Python.
"""

from __future__ import annotations

from dataclasses import dataclass

# Reasoning modes that require a specific tool. Native modes need none.
_REQUIRED_TOOL: dict[str, str] = {
    "PYTHON": "python_reason",
    "SHELL": "shell",
    "MCP": "mcp",
    "MEMORY": "memory",
}


@dataclass(frozen=True)
class ToolAvailability:
    """Which tools the current session may use. ctx_execute is deliberately
    absent: the router never exposes a blanket execution permission."""

    python_reason: bool = False
    shell: bool = False
    mcp: bool = False
    memory: bool = False

    def as_dict(self) -> dict[str, bool]:
        return {
            "python_reason": self.python_reason,
            "shell": self.shell,
            "mcp": self.mcp,
            "memory": self.memory,
        }


def required_tool(mode: str) -> str | None:
    """Return the tool a mode requires, or None for native modes."""
    return _REQUIRED_TOOL.get(mode)


def can_use(mode: str, availability: ToolAvailability) -> bool:
    """True when the mode's required tool is available (native modes always True)."""
    tool = _REQUIRED_TOOL.get(mode)
    if tool is None:
        return True
    return getattr(availability, tool, False)
