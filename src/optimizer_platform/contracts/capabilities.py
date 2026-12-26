"""Adapter capability declarations.

Adapters must declare what they support. Required capabilities that are not
declared are rejected explicitly — never silently discarded.
"""

from __future__ import annotations

from dataclasses import dataclass, field

CAP_CANCEL = "cancel"
CAP_RESUME = "resume"
CAP_CONFIG_EXPORT = "config_export"
CAP_COST_REPORTING = "cost_reporting"
CAP_REASONING_SETTINGS = "reasoning_settings"
CAP_NESTED_MODEL_CALLS = "nested_model_calls"

ALL_CAPABILITIES = frozenset(
    {
        CAP_CANCEL,
        CAP_RESUME,
        CAP_CONFIG_EXPORT,
        CAP_COST_REPORTING,
        CAP_REASONING_SETTINGS,
        CAP_NESTED_MODEL_CALLS,
    }
)


class UnsupportedCapability(Exception):
    """Raised when an adapter lacks a required capability."""


@dataclass(frozen=True)
class AdapterCapabilities:
    supported: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        unknown = self.supported - ALL_CAPABILITIES
        if unknown:
            raise UnsupportedCapability(f"unknown capabilities declared: {sorted(unknown)}")

    def supports(self, required: frozenset[str]) -> bool:
        return required <= self.supported

    def require(self, required: frozenset[str]) -> None:
        missing = required - self.supported
        if missing:
            raise UnsupportedCapability(f"adapter lacks required capabilities: {sorted(missing)}")
