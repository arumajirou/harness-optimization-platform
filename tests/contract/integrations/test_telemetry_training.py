import importlib


def _event():
    events = importlib.import_module("optimizer_platform.contracts.events")
    return events.Event(
        experiment_id="experiment-1",
        kind="trial_finished",
        payload={"candidate_hash": "c" * 64},
    )


def test_opik_telemetry_forwards_events_through_injected_client():
    module = importlib.import_module("optimizer_platform.integrations.telemetry.opik")

    class Client:
        def __init__(self):
            self.events = []

        def log_event(self, event):
            self.events.append(event)

    client = Client()
    telemetry = module.OpikTelemetry(client, enabled=True)
    event = _event()

    result = telemetry.record(event)

    assert result.status == "DELIVERED"
    assert client.events == [event]
    assert telemetry.capabilities().supported == frozenset()


def test_opik_telemetry_contains_client_failures_without_secret_messages():
    module = importlib.import_module("optimizer_platform.integrations.telemetry.opik")

    class Client:
        def log_event(self, event):
            raise RuntimeError("credential=do-not-copy")

    telemetry = module.OpikTelemetry(Client(), enabled=True)

    result = telemetry.record(_event())

    assert result.status == "FAILED"
    assert result.reason == "RuntimeError"
    assert "do-not-copy" not in result.reason


def test_opik_telemetry_is_disabled_by_default():
    module = importlib.import_module("optimizer_platform.integrations.telemetry.opik")

    class Client:
        def log_event(self, event):
            raise AssertionError("disabled telemetry must not call the client")

    result = module.OpikTelemetry(Client()).record(_event())

    assert result.status == "NOT_RUN"
    assert result.reason == "disabled"


def test_agent_lightning_training_is_independent_and_disabled_by_default():
    module = importlib.import_module("optimizer_platform.integrations.training.agent_lightning")
    ports = importlib.import_module("optimizer_platform.contracts.ports")
    contracts = importlib.import_module("optimizer_platform.contracts.training")

    class Client:
        def train(self, request):
            raise AssertionError("disabled training must not call the client")

    trainer = module.AgentLightningTraining(Client())
    request = contracts.TrainingRequest(
        candidate_hash="c" * 64,
        dataset_ref="fixture://paired-v1",
        parameters={"objective": "quality"},
    )

    result = trainer.start(request)

    assert isinstance(trainer, ports.Training)
    assert result.status == "NOT_RUN"
    assert result.reason == "disabled"
    assert trainer.capabilities().supported == frozenset()


def test_agent_lightning_training_forwards_only_training_request_contract():
    module = importlib.import_module("optimizer_platform.integrations.training.agent_lightning")
    contracts = importlib.import_module("optimizer_platform.contracts.training")

    class Client:
        def __init__(self):
            self.requests = []

        def train(self, request):
            self.requests.append(request)
            return contracts.TrainingResult(
                training_id="training-1",
                status="RUNNING",
                model_ref="candidate-model",
            )

    client = Client()
    trainer = module.AgentLightningTraining(client, enabled=True)
    request = contracts.TrainingRequest(
        candidate_hash="c" * 64,
        dataset_ref="fixture://paired-v1",
        parameters={"objective": "quality"},
    )

    result = trainer.start(request)

    assert client.requests == [request]
    assert result.training_id == "training-1"
    assert result.status == "RUNNING"
    assert result.model_ref == "candidate-model"


def test_agent_lightning_training_contains_client_failures_without_secret_messages():
    module = importlib.import_module("optimizer_platform.integrations.training.agent_lightning")
    contracts = importlib.import_module("optimizer_platform.contracts.training")

    class Client:
        def train(self, request):
            raise RuntimeError("credential=do-not-copy")

    trainer = module.AgentLightningTraining(Client(), enabled=True)
    request = contracts.TrainingRequest(
        candidate_hash="c" * 64,
        dataset_ref="fixture://paired-v1",
    )

    result = trainer.start(request)

    assert result.status == "FAILED"
    assert result.reason == "RuntimeError"
    assert "do-not-copy" not in result.reason
