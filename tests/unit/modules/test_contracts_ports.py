from optimizer_platform.contracts.ports import ModelBackend, ModelResponse
from optimizer_platform.integrations.fakes import FakeModelBackend


def test_fake_model_backend_satisfies_port():
    backend = FakeModelBackend(response_text="hi", cost_micro_usd=5)
    assert isinstance(backend, ModelBackend)
    assert backend.generate("p", "m").text == "hi"
    assert backend.calls == [("p", "m")]


def test_model_response_missing_usage_is_unknown_not_zero():
    response = ModelResponse(text="ok", model_ref="m")
    assert response.cost_micro_usd is None

    backend = FakeModelBackend(response_text="ok")
    assert backend.generate("p", "m").cost_micro_usd is None
