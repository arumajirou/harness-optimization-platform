"""Tool availability and permission enforcement for the reasoning router.

The router must never select a method whose tool is unavailable, and must
never grant unrestricted ctx_execute. These tests pin those boundaries.
"""

from optimizer_platform.modules.reasoning.tools import (
    ToolAvailability,
    can_use,
    required_tool,
)


def test_python_requires_python_reason_tool():
    avail = ToolAvailability(python_reason=False, shell=True, mcp=True, memory=True)
    assert required_tool("PYTHON") == "python_reason"
    assert not can_use("PYTHON", avail)


def test_shell_requires_shell_permission():
    avail = ToolAvailability(python_reason=True, shell=False, mcp=True, memory=True)
    assert required_tool("SHELL") == "shell"
    assert not can_use("SHELL", avail)


def test_mcp_requires_mcp_tool():
    avail = ToolAvailability(python_reason=True, shell=True, mcp=False, memory=True)
    assert required_tool("MCP") == "mcp"
    assert not can_use("MCP", avail)


def test_memory_requires_memory_tool():
    avail = ToolAvailability(python_reason=True, shell=True, mcp=True, memory=False)
    assert required_tool("MEMORY") == "memory"
    assert not can_use("MEMORY", avail)


def test_native_modes_need_no_special_tool():
    avail = ToolAvailability(python_reason=False, shell=False, mcp=False, memory=False)
    assert can_use("NATIVE_SIMPLE", avail)
    assert can_use("NATIVE_DEEP", avail)
    assert can_use("HYBRID", avail)  # hybrid degrades to native when tools missing


def test_no_unrestricted_ctx_execute():
    # The router never exposes a blanket ctx_execute permission.
    avail = ToolAvailability(python_reason=True, shell=True, mcp=True, memory=True)
    assert not hasattr(avail, "ctx_execute")
    assert "ctx_execute" not in avail.as_dict()
