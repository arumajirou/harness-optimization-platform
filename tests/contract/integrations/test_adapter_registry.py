import importlib

import pytest

from optimizer_platform.contracts.capabilities import (
    ALL_CAPABILITIES,
    CAP_CANCEL,
    AdapterCapabilities,
    UnsupportedCapability,
)


def test_registry_lazily_returns_an_enabled_adapter():
    module = importlib.import_module("optimizer_platform.bootstrap.adapter_registry")
    calls = []

    class Adapter:
        def capabilities(self):
            return AdapterCapabilities(ALL_CAPABILITIES)

    def factory():
        calls.append("created")
        return Adapter()

    registration = module.AdapterRegistration(
        name="fake",
        capabilities=AdapterCapabilities(ALL_CAPABILITIES),
        enabled=True,
        contract_test_result="PASS",
    )
    registry = module.AdapterRegistry()
    registry.register(registration, factory)

    assert registry.list() == (registration,)
    assert calls == []
    assert isinstance(registry.get("fake"), Adapter)
    assert calls == ["created"]


def test_disabled_registration_is_not_instantiated():
    module = importlib.import_module("optimizer_platform.bootstrap.adapter_registry")
    calls = []

    class Adapter:
        def capabilities(self):
            return AdapterCapabilities(ALL_CAPABILITIES)

    def factory():
        calls.append("created")
        return Adapter()

    registry = module.AdapterRegistry()
    registry.register(
        module.AdapterRegistration(
            name="disabled",
            capabilities=AdapterCapabilities(ALL_CAPABILITIES),
        ),
        factory,
    )

    with pytest.raises(Exception, match="disabled"):
        registry.get("disabled")
    assert calls == []


def test_required_capabilities_are_checked_before_adapter_creation():
    module = importlib.import_module("optimizer_platform.bootstrap.adapter_registry")
    calls = []

    class Adapter:
        def capabilities(self):
            return AdapterCapabilities()

    def factory():
        calls.append("created")
        return Adapter()

    registry = module.AdapterRegistry()
    registry.register(
        module.AdapterRegistration(
            name="limited",
            capabilities=AdapterCapabilities(),
            enabled=True,
            contract_test_result="PASS",
        ),
        factory,
    )

    with pytest.raises(UnsupportedCapability):
        registry.get("limited", required_capabilities=frozenset({CAP_CANCEL}))
    assert calls == []


def test_registration_cannot_claim_unsupported_adapter_capabilities():
    module = importlib.import_module("optimizer_platform.bootstrap.adapter_registry")

    class Adapter:
        def capabilities(self):
            return AdapterCapabilities()

    registry = module.AdapterRegistry()
    registry.register(
        module.AdapterRegistration(
            name="overclaiming",
            capabilities=AdapterCapabilities(ALL_CAPABILITIES),
            enabled=True,
            contract_test_result="PASS",
        ),
        Adapter,
    )

    with pytest.raises(UnsupportedCapability):
        registry.get("overclaiming")


def test_enabled_registration_requires_a_passing_contract_test():
    module = importlib.import_module("optimizer_platform.bootstrap.adapter_registry")

    with pytest.raises(ValueError, match="contract"):
        module.AdapterRegistration(
            name="unverified",
            capabilities=AdapterCapabilities(ALL_CAPABILITIES),
            enabled=True,
            contract_test_result="NOT_RUN",
        )


def test_duplicate_registration_is_rejected():
    module = importlib.import_module("optimizer_platform.bootstrap.adapter_registry")
    registration = module.AdapterRegistration(
        name="fake",
        capabilities=AdapterCapabilities(ALL_CAPABILITIES),
    )
    registry = module.AdapterRegistry()
    registry.register(registration, object)

    with pytest.raises(ValueError, match="already"):
        registry.register(registration, object)


@pytest.mark.parametrize(
    "overrides",
    [
        {"name": ""},
        {"enabled": "yes", "contract_test_result": "PASS"},
        {"contract_test_result": "UNKNOWN"},
    ],
)
def test_registration_rejects_invalid_metadata(overrides):
    module = importlib.import_module("optimizer_platform.bootstrap.adapter_registry")
    values = {
        "name": "adapter",
        "capabilities": AdapterCapabilities(ALL_CAPABILITIES),
        "enabled": False,
        "contract_test_result": "NOT_RUN",
    }
    values.update(overrides)

    with pytest.raises(ValueError):
        module.AdapterRegistration(**values)
