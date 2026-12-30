"""Lazy registration of optional adapters and their declared capabilities."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from optimizer_platform.contracts.capabilities import AdapterCapabilities


@dataclass(frozen=True)
class AdapterRegistration:
    name: str
    capabilities: AdapterCapabilities
    enabled: bool = False
    contract_test_result: str = "NOT_RUN"

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("adapter name must be a non-empty string")
        if not isinstance(self.enabled, bool):
            raise ValueError("adapter enabled flag must be boolean")  # noqa: TRY004
        if self.contract_test_result not in {"PASS", "FAIL", "NOT_RUN", "INCONCLUSIVE"}:
            raise ValueError("unknown adapter contract test result")
        if self.enabled and self.contract_test_result != "PASS":
            raise ValueError("enabled adapters require a PASS contract test")


class AdapterUnavailable(Exception):
    """Raised when a registered adapter is not enabled for use."""


class AdapterRegistry:
    def __init__(self) -> None:
        self._registrations: dict[str, AdapterRegistration] = {}
        self._factories: dict[str, Callable[[], Any]] = {}
        self._instances: dict[str, Any] = {}

    def register(
        self, registration: AdapterRegistration, factory: Callable[[], Any]
    ) -> None:
        if registration.name in self._registrations:
            raise ValueError(f"adapter {registration.name} is already registered")
        self._registrations[registration.name] = registration
        self._factories[registration.name] = factory

    def list(self) -> tuple[AdapterRegistration, ...]:
        return tuple(self._registrations.values())

    def get(
        self,
        name: str,
        required_capabilities: frozenset[str] = frozenset(),
    ) -> Any:
        registration = self._registrations[name]
        if not registration.enabled:
            raise AdapterUnavailable(f"adapter {name} is disabled")
        registration.capabilities.require(required_capabilities)
        if name not in self._instances:
            instance = self._factories[name]()
            instance.capabilities().require(registration.capabilities.supported)
            self._instances[name] = instance
        return self._instances[name]
