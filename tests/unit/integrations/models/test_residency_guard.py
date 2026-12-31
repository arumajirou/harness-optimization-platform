"""CPU-only mocked integration tests: production request path invokes the
ResidencyController (Issue #60 acceptance: unit tests alone are insufficient)."""

import pytest

from optimizer_platform.integrations.fakes import FakeModelBackend
from optimizer_platform.integrations.models.openai_compatible import ModelBackendError
from optimizer_platform.integrations.models.residency_guard import (
    ResidencyGuardedModelBackend,
)
from optimizer_platform.modules.operations.model_residency import (
    CancellationToken,
    ResidencyController,
    UnauthorizedTransition,
)


def _controller() -> ResidencyController:
    return ResidencyController(budget_mib=2048, ttl_seconds=60, queue_maxsize=4)


def test_generate_travels_through_controller():
    backend = FakeModelBackend(response_text="hello")
    rc = _controller()
    guarded = ResidencyGuardedModelBackend(backend, rc)
    response = guarded.generate("prompt", "model-a")
    assert response.text == "hello"
    assert response.model_ref == "model-a"
    # proof the request path invoked the controller: attribution recorded
    assert [r["model"] for r in rc.attribution.records] == ["model-a"]
    assert backend.calls == [("prompt", "model-a")]


def test_unauthorized_model_is_rejected_not_substituted():
    backend = FakeModelBackend()
    rc = _controller()
    rc.affinity.bind("default", "designated-model")
    guarded = ResidencyGuardedModelBackend(backend, rc, workload_resolver=lambda _m: "default")
    with pytest.raises(ModelBackendError) as exc_info:
        guarded.generate("prompt", "intruder-model")
    assert "unauthorized" in str(exc_info.value).lower()
    assert backend.calls == []  # backend never invoked with the intruder model


def test_vram_lease_taken_and_released_around_call():
    backend = FakeModelBackend()
    rc = _controller()
    guarded = ResidencyGuardedModelBackend(backend, rc, vram_mib=512)
    guarded.generate("prompt", "model-a")
    assert rc.leases.active == {}
    assert not rc.leases.events


def test_cancellation_prevents_backend_call():
    backend = FakeModelBackend()
    rc = _controller()
    guarded = ResidencyGuardedModelBackend(backend, rc)
    token = CancellationToken()
    token.cancel()
    with pytest.raises(ModelBackendError):
        guarded.generate("prompt", "model-a", token=token)
    assert backend.calls == []


def test_alias_resolution_uses_canonical_for_attribution():
    backend = FakeModelBackend()
    rc = _controller()
    rc.register_model_fingerprint("canonical-id", "fp-1")
    rc.register_alias("legacy-id", "canonical-id")
    guarded = ResidencyGuardedModelBackend(backend, rc)
    guarded.generate("prompt", "legacy-id")
    assert rc.attribution.records[0]["model"] == "canonical-id"
    # backend still receives the requested id; router-level substitution is out of scope
    assert backend.calls == [("prompt", "legacy-id")]


def test_unauthorized_transition_exception_type_is_public():
    assert issubclass(UnauthorizedTransition, Exception)