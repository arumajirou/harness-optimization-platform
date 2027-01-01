"""Reasoning mode enum, shared by router and budget to avoid a circular import."""

from __future__ import annotations

from enum import Enum


class ReasoningMode(str, Enum):
    NATIVE_SIMPLE = "NATIVE_SIMPLE"
    NATIVE_DEEP = "NATIVE_DEEP"
    PYTHON = "PYTHON"
    SHELL = "SHELL"
    MCP = "MCP"
    MEMORY = "MEMORY"
    HYBRID = "HYBRID"
