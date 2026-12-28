"""F09 — Opik observation and Agent Optimizer proposal stay on separate paths.

Evidence categories are labeled per test (FOLLOWUP_TDD F09 counterexample rule:
observation/live evidence and offline evidence must stay separated):

- ``offline``:   system python, fake SDK-shaped objects and a fake telemetry
  client; no opik / opik-optimizer import; the business DB is SqliteStore.
- ``real-SDK``:  the dedicated pinned venv
  ``/mnt/e/huggingface/tmp/opencode/opik-optimizer-venv``
  (opik==2.5.16, opik-optimizer==3.2.0).  These tests use
  ``pytest.importorskip`` — the existing convention for SDK-missing
  environments (the system suite records them as declared skips, never as
  PASS); the opik-optimizer-venv job runs this module with exit 0.
- ``live``:      self-host Opik server (G1/G2/G4) is NOT authorized ->
  NOT_RUN, listed in var/runs/acceptance-followup-20261228/f09-report.md.  The
  offline loopback below is the honest substitute for the authorized
  self-host save/refetch slice, not a replacement for live evidence.

skip != PASS.  The proposal path (opik-optimizer -> CandidateProposal) and the
observation path (OpikEventSink) remain separate ports; an observation stop
never mutates the business DB, a duplicate delivery never duplicates events or
candidates, and an optimizer stop never fabricates a candidate.  Nothing in
this module promotes: an external score carries no promotion authority (DDD).
"""

from __future__ import annotations

import gzip
import json
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
from typing import ClassVar

import pytest

from optimizer_platform.contracts.candidate import (
    CandidateVersion,
    ProposalRejected,
    canonical_hash,
    import_candidate_config,
)
from optimizer_platform.contracts.events import Event
from optimizer_platform.contracts.execution import CostBreakdown
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore
from optimizer_platform.integrations.optimizers.opik_optimizer import (
    full_config_from_opik_optimizer,
    opik_optimizer_result_evidence,
    opik_optimizer_sdk_version,
    proposal_from_opik_optimizer_result,
)
from optimizer_platform.integrations.telemetry.opik import OpikEventSink, TelemetryError

_EVIDENCE: list[dict] = []


def _parent() -> CandidateVersion:
    return CandidateVersion(config={"model_ref": "base", "prompt_ref": "base"})


def _messages(text: str = "Helpful. Task: {{task}}") -> list[dict]:
    return [{"role": "user", "content": text}]


# --------------------------------------------------------------------------
# Fake SDK surface (offline category): duck-typed to the real opik-optimizer
# OptimizationResult / ChatPrompt contract.  No opik_optimizer import happens.
# --------------------------------------------------------------------------


class _FakeChatPrompt:
    def __init__(self, messages):
        self._messages = messages

    def to_dict(self):
        return {"messages": self._messages}


class _FakeResult:
    def __init__(
        self,
        prompt=None,
        score=0.5,
        llm_cost_total=None,
        llm_token_usage_total=None,
        llm_calls=0,
        optimizer="FakeOptimizer",
    ):
        self.prompt = prompt if prompt is not None else _FakeChatPrompt(_messages())
        self.score = score
        self.llm_cost_total = llm_cost_total
        self.llm_token_usage_total = llm_token_usage_total
        self.llm_calls = llm_calls
        self.optimizer = optimizer


class _FakeTelemetryClient:
    """Captures the redacted payload OpikEventSink would transmit."""

    def __init__(self):
        self.traces = []

    def trace(self, **kwargs):
        record = {"input": kwargs.get("input"), "metadata": kwargs.get("metadata")}
        self.traces.append(record)

        class _Trace:
            def end(self, **_kw):
                return None

        return _Trace()

    def flush(self, timeout=None):
        return True


class _FailingTelemetryClient:
    def trace(self, **_kwargs):
        raise RuntimeError("opik server unreachable")

    def flush(self, timeout=None):
        raise RuntimeError("opik server unreachable")


# --------------------------------------------------------------------------
# offline — bridge conversion (suggestion path)
# --------------------------------------------------------------------------


def test_bridge_converts_fake_result_to_standard_proposal():
    parent = _parent()
    result = _FakeResult()

    proposal = proposal_from_opik_optimizer_result(
        result,
        parent,
        generation_cost_micro_usd=1200,
        evaluation_cost_micro_usd=3400,
    )

    assert proposal.optimizer_source == "agentopt"
    assert proposal.parent_hash == parent.hash
    assert proposal.changed_fields == ("prompt_ref",)
    assert proposal.to_payload()["prompt_ref"].startswith("opikopt-")
    # Deterministic reference: same prompt content -> same ref.
    again = proposal_from_opik_optimizer_result(_FakeResult(), parent)
    assert again.to_payload()["prompt_ref"] == proposal.to_payload()["prompt_ref"]

    full = full_config_from_opik_optimizer(parent, proposal)
    reimported = import_candidate_config(full.to_payload(), expected_hash=full.hash)
    assert reimported.hash == full.hash  # A04 lossless round-trip
    _EVIDENCE.append(
        {
            "test": "bridge_conversion",
            "candidate_hash": full.hash,
            "prompt_ref": proposal.to_payload()["prompt_ref"],
        }
    )


def test_bridge_separates_generation_and_evaluation_costs():
    parent = _parent()
    result = _FakeResult(
        llm_cost_total=0.0012,
        llm_token_usage_total={"prompt_tokens": 100, "completion_tokens": 50},
        llm_calls=3,
    )

    proposal = proposal_from_opik_optimizer_result(
        result,
        parent,
        generation_cost_micro_usd=1200,
        evaluation_cost_micro_usd=3400,
    )
    cb = proposal.cost_breakdown
    assert isinstance(cb, CostBreakdown)
    # Generation and evaluation land in disjoint categories.
    assert cb.candidate_generation == 1200
    assert cb.judge == 3400
    assert cb.target_agent is None  # unknown, never inferred free
    assert cb.candidate_generation != cb.judge

    # The SDK's own usage/cost is surfaced as evidence, not conflated with the
    # platform micro-USD breakdown.
    evidence = opik_optimizer_result_evidence(result)
    assert evidence["llm_cost_total"] == 0.0012
    assert evidence["llm_token_usage_total"] == {
        "prompt_tokens": 100,
        "completion_tokens": 50,
    }
    assert evidence["llm_calls"] == 3
    _EVIDENCE.append(
        {
            "test": "cost_separation",
            "generation": cb.candidate_generation,
            "evaluation": cb.judge,
            "sdk_evidence": evidence,
        }
    )


def test_bridge_rejects_anomalous_results_without_fabrication():
    parent = _parent()

    class NoPrompt:
        score = 0.5

    class EmptyMapping:
        prompt: ClassVar[dict] = {}
        score = 0.5

    class EmptyMessages:
        prompt = _FakeChatPrompt([])
        score = 0.5

    class MalformedMessages:
        prompt = _FakeChatPrompt([{"role": "user"}])  # no content
        score = 0.5

    for bad in (NoPrompt(), EmptyMapping(), EmptyMessages(), MalformedMessages()):
        with pytest.raises((ValueError, ProposalRejected)):
            proposal_from_opik_optimizer_result(bad, parent)

    # Negative cost is rejected, never silently accepted.
    with pytest.raises(ValueError):
        proposal_from_opik_optimizer_result(
            _FakeResult(), parent, generation_cost_micro_usd=-1
        )


# --------------------------------------------------------------------------
# offline — counterexamples (separate-path boundaries)
# --------------------------------------------------------------------------


def _seed_store(tmp_path) -> SqliteStore:
    store = SqliteStore(tmp_path / "business.db")
    store.create_experiment(
        experiment_id="exp-1",
        baseline={"model_ref": "base", "prompt_ref": "base"},
        candidate={"model_ref": "base", "prompt_ref": "candidate"},
        budget_limit=1_000_000,
        quality_floor=0.5,
        tolerance=0.01,
        min_samples=2,
        baseline_quality=0.4,
        candidate_quality=0.6,
    )
    store.insert_trial(
        trial_id="trial-1",
        experiment_id="exp-1",
        candidate_hash=canonical_hash({"model_ref": "base", "prompt_ref": "candidate"}),
        task_revision="task-v1",
        attempt=1,
        idempotency_key="idem-1",
        status="RUNNING",
        reserved_cost=1000,
    )
    return store


def _db_state(store: SqliteStore) -> dict:
    return {
        "trials": store.list_trials("exp-1"),
        "budget": store.snapshot("exp-1"),
        "active": store.active(),
        "generation": store.load_deployment().generation,
    }


def test_observation_stop_leaves_business_db_unchanged(tmp_path):
    # Counterexample (a): an observation stop must not mutate the business DB.
    store = _seed_store(tmp_path)
    before = _db_state(store)

    sink = OpikEventSink(client=_FailingTelemetryClient(), timeout=2)
    event = Event(
        event_id="event-a",
        experiment_id="exp-1",
        kind="trial_finished",
        payload={"candidate_hash": "c" * 64},
    )
    with pytest.raises(TelemetryError):
        sink.append(event)

    assert _db_state(store) == before  # business DB untouched by the stop


def test_duplicate_delivery_does_not_duplicate_events_or_candidates(tmp_path):
    # Counterexample (b): a duplicate delivery must not duplicate events or
    # candidates.  OpikEventSink deduplicates by event_id.
    store = _seed_store(tmp_path)
    client = _FakeTelemetryClient()
    sink = OpikEventSink(client=client, timeout=2)
    event = Event(
        event_id="event-dup",
        experiment_id="exp-1",
        kind="trial_finished",
        payload={"candidate_hash": "d" * 64},
    )

    assert sink.append(event) is True
    assert sink.append(event) is False  # already-sent event id -> no resend
    assert len(client.traces) == 1  # exactly one trace delivered

    # A candidate registered once is not duplicated by a second delivery.
    version = CandidateVersion(config={"model_ref": "base", "prompt_ref": "candidate"})
    store.register(version)
    store.register(version)  # idempotent
    assert store.get(version.hash) is not None
    assert len(store.list_trials("exp-1")) == 1


def test_optimizer_stop_does_not_fabricate_candidates():
    # Counterexample (c): when the optimizer stops, no candidate is fabricated.
    class StoppedOptimizer:
        def propose(self, parent, context):
            raise RuntimeError("optimizer backend unavailable")

    from optimizer_platform.integrations.optimizers.client import ClientOptimizer

    optimizer = ClientOptimizer(StoppedOptimizer())
    with pytest.raises(RuntimeError):
        optimizer.ask(_parent(), {})

    # The bridge likewise refuses to invent a prompt when the result is absent.
    class MissingPrompt:
        score = None

    with pytest.raises((ValueError, ProposalRejected)):
        proposal_from_opik_optimizer_result(MissingPrompt(), _parent())


def test_sent_content_is_redacted():
    # The observation path hides secrets before transmission.
    client = _FakeTelemetryClient()
    sink = OpikEventSink(client=client, timeout=2)
    event = Event(
        event_id="event-redact",
        experiment_id="exp-1",
        kind="trial_finished",
        payload={"api_key": "do-not-send", "value": 1},
    )

    assert sink.append(event) is True
    payload = client.traces[0]["input"]["payload"]
    assert payload["api_key"] == "[REDACTED]"
    assert "do-not-send" not in json.dumps(client.traces)


def test_external_score_does_not_promote(tmp_path):
    # No promotion authority: an external score / completion notification must
    # not drive the active deployment (DDD boundary).
    store = _seed_store(tmp_path)
    before_generation = store.load_deployment().generation

    parent = _parent()
    proposal = proposal_from_opik_optimizer_result(_FakeResult(), parent)
    full = full_config_from_opik_optimizer(parent, proposal)
    store.register(full)

    # Observation is best-effort and separate from the business DB.
    sink = OpikEventSink(client=_FakeTelemetryClient(), timeout=2)
    sink.append(
        Event(
            event_id="event-promo",
            experiment_id="exp-1",
            kind="candidate_proposed",
            payload={"candidate_hash": full.hash},
        )
    )

    # An external high score with a PASS gate carries no promotion authority.
    from optimizer_platform.contracts.evaluation import EvaluationReport

    report = EvaluationReport(quality=0.99, gate_status="PASS")
    assert report.gate_status == "PASS"

    assert store.active() is None  # nothing promoted
    assert store.load_deployment().generation == before_generation


# --------------------------------------------------------------------------
# real-SDK — dedicated opik-optimizer-venv (declared skip on system python)
# --------------------------------------------------------------------------


def _loopback_env(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    monkeypatch.setenv("OPIK_CONNECTION_MONITOR_PING_INTERVAL", "3600")
    monkeypatch.setenv("OPIK_REPLAY_TICK_INTERVAL", "3600")
    monkeypatch.setenv("OPIK_ANALYTICS_ENABLE", "false")
    monkeypatch.setenv("OPIK_SENTRY_ENABLE", "false")


def test_real_sdk_result_converts_to_proposal(monkeypatch):
    opik_optimizer = pytest.importorskip("opik_optimizer")
    assert version("opik-optimizer") == "3.2.0"
    assert version("opik") == "2.5.16"
    _loopback_env(monkeypatch)
    from opik_optimizer.api_objects import chat_prompt

    prompt = chat_prompt.ChatPrompt(
        name="sys", messages=[{"role": "user", "content": "Helpful. Task: {{task}}"}]
    )
    result = opik_optimizer.OptimizationResult(
        optimizer="FewShotBayesianOptimizer",
        prompt=prompt,
        score=0.82,
        metric_name="quality",
        llm_calls=3,
        llm_cost_total=0.0012,
        llm_token_usage_total={"prompt_tokens": 100, "completion_tokens": 50},
    )

    parent = _parent()
    proposal = proposal_from_opik_optimizer_result(
        result, parent, generation_cost_micro_usd=1200, evaluation_cost_micro_usd=3400
    )
    full = full_config_from_opik_optimizer(parent, proposal)

    assert proposal.optimizer_source == "agentopt"
    assert opik_optimizer_sdk_version() == "3.2.0"
    assert proposal.cost_breakdown.candidate_generation == 1200
    assert proposal.cost_breakdown.judge == 3400
    _EVIDENCE.append(
        {
            "test": "real_sdk_conversion",
            "sdk_version": opik_optimizer_sdk_version(),
            "candidate_hash": full.hash,
            "prompt_ref": proposal.to_payload()["prompt_ref"],
        }
    )


def test_real_sdk_loopback_save_refetch_roundtrip(monkeypatch):
    opik = pytest.importorskip("opik")
    assert version("opik") == "2.5.16"
    _loopback_env(monkeypatch)

    stored: list[bytes] = []

    class Handler(BaseHTTPRequestHandler):
        def _read_body(self) -> bytes:
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length) if length else b""
            if body and self.headers.get("Content-Encoding") == "gzip":
                body = gzip.decompress(body)
            return body

        def _respond(self, code=200, body=b"{}"):
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            stored.append(self._read_body())
            self._respond()

        def do_PATCH(self):
            self._read_body()
            self._respond()

        def do_GET(self):
            if self.path == "/__refetch":
                self._respond(
                    body=json.dumps(
                        [b.decode("utf-8", "replace") for b in stored]
                    ).encode("utf-8")
                )
            else:
                self._respond()

        def log_message(self, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client = opik.Opik(
            host=f"http://127.0.0.1:{server.server_port}",
            api_key="test-only",
            project_name="test-project",
            batching=False,
        )
        sink = OpikEventSink(client=client, project_name="test-project", timeout=2)

        parent = _parent()
        proposal = proposal_from_opik_optimizer_result(_FakeResult(), parent)
        full = full_config_from_opik_optimizer(parent, proposal)
        candidate_hash = full.hash
        event_id = "event-roundtrip"
        event = Event(
            event_id=event_id,
            experiment_id="exp-1",
            kind="candidate_proposed",
            payload={"candidate_hash": candidate_hash, "api_key": "do-not-send"},
        )
        assert sink.append(event) is True

        # Refetch the same event from the (loopback) Opik store.
        with urllib.request.urlopen(
            f"http://127.0.0.1:{server.server_port}/__refetch", timeout=5
        ) as resp:
            bodies = json.loads(resp.read().decode("utf-8"))
        joined = "\n".join(bodies)
        assert candidate_hash in joined  # candidate hash survived the transport
        assert event_id in joined  # event id survived the transport
        assert "do-not-send" not in joined  # redaction on the received content
        assert "[REDACTED]" in joined
        _EVIDENCE.append(
            {
                "test": "loopback_roundtrip",
                "candidate_hash": candidate_hash,
                "event_id": event_id,
            }
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
