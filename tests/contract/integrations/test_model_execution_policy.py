"""F10 (Issue #23) evidence: model execution permit, usage, switching and stop.

Transport class: every execution below is **simulated loopback HTTP**
(ThreadingHTTPServer on 127.0.0.1, openai_compatible_http convention).
Zero-communication claims are proven by the server-side request counter,
never by the absence of exceptions.  Real local servers and external APIs
(A15; gates G1/G2/G5) are NOT permitted in this run and are recorded
NOT_RUN/BLOCKED in var/runs/acceptance-followup-20261228/f10-report.md;
nothing in this file claims live evidence.

Contract map (FOLLOWUP_TDD F10 / R01 / P02 P03 P07 P10 / A06 / A15):

| # | scenario                                  | transport            | proof                          |
|---|-------------------------------------------|----------------------|--------------------------------|
| 1 | normal response + permit gate + evidence  | simulated loopback   | server count == 1              |
| 2 | stream (unsupported) -> state unknown     | simulated loopback   | server count == 1, no retry    |
| 3 | tool call -> rejected, no fabrication     | simulated loopback   | server count == 1              |
| 4 | usage preserved / token pricing           | simulated loopback   | server count == 2              |
| 5 | timeout -> state unknown, never retried   | simulated loopback   | server count == 1              |
| 6 | model switch: per-model cost/request id   | simulated loopback   | server count == 2              |
| 7 | counter: expired permit                   | simulated loopback   | server count == 0              |
| 8 | counter: insufficient budget              | simulated loopback   | server count == 0              |
| 9 | counter: destination mismatch + CLI gate  | simulated loopback   | server count == 0              |
| 10| regression: default CLI restriction kept  | simulated loopback   | server count == 0              |
| 11| A06: timeout holds reservation, no resend | simulated loopback   | server count frozen at 1       |
| 12| over-limit actual -> debt, not truncated  | simulated loopback   | server count == 2              |
| 13| watchdog stop reason persisted            | no transport (fake)  | injected probe/start only      |
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from optimizer_platform.bootstrap.experiment_runner import ensure_resumable_dispatch
from optimizer_platform.contracts.events import Event
from optimizer_platform.contracts.execution import (
    ExecutionReconciliationRequired,
    ExecutionRequest,
)
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore
from optimizer_platform.integrations.models.execution_gate import (
    check_execution_permit,
)
from optimizer_platform.integrations.models.live_call_policy import LiveCallPolicy
from optimizer_platform.integrations.models.model_runner import ModelBackendRunner
from optimizer_platform.integrations.models.openai_compatible import (
    ModelBackendError,
    OpenAICompatibleModelBackend,
)
from optimizer_platform.integrations.models.service_watchdog import (
    ServiceWatchdog,
    WatchTarget,
)
from optimizer_platform.modules.experiments.domain import BudgetError

_TRANSPORT = "simulated_loopback"


# --- loopback mock server (openai_compatible_http convention) ----------------


def _json(payload: dict[str, Any]) -> tuple[int, str, bytes]:
    return 200, "application/json", json.dumps(payload).encode()


def _behavior(parsed: dict[str, Any]) -> tuple[int, str, bytes] | None:
    model = parsed.get("model", "")
    if model == "model-slow":
        time.sleep(0.5)  # longer than the client timeout below
        return _json(
            {"id": "chatcmpl-slow", "choices": [{"message": {"content": "late"}}]}
        )
    if model == "model-stream":
        # SSE stream: the backend has no stream support (contract test 2).
        return (
            200,
            "text/event-stream",
            b'data: {"choices":[{"message":{"content":"chunk"}}]}\n\ndata: [DONE]\n\n',
        )
    if model == "model-tool":
        return _json(
            {
                "id": "chatcmpl-tool",
                "choices": [
                    {
                        "message": {
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {"name": "lookup", "arguments": "{}"},
                                }
                            ],
                        }
                    }
                ],
            }
        )
    if model == "model-usage":
        return _json(
            {
                "id": "chatcmpl-usage",
                "choices": [{"message": {"content": "u"}}],
                "usage": {
                    "prompt_tokens": 5,
                    "completion_tokens": 7,
                    "total_tokens": 12,
                },
            }
        )
    costs = {
        "model-normal": (
            "chatcmpl-normal",
            "ok",
            {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3},
            100,
        ),
        "model-a": (
            "chatcmpl-a",
            "a-response",
            {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3},
            100,
        ),
        "model-b": (
            "chatcmpl-b",
            "b-response",
            {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6},
            250,
        ),
        "model-over": (
            "chatcmpl-over",
            "over",
            {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            320,
        ),
    }
    if model in costs:
        request_id, content, usage, cost = costs[model]
        return _json(
            {
                "id": request_id,
                "choices": [{"message": {"content": content}}],
                "usage": usage,
                "cost_micro_usd": cost,
            }
        )
    return _json({"choices": [{"message": {"content": "unexpected-model"}}]})


@contextmanager
def _loopback_server() -> Iterator[tuple[int, list[dict[str, Any]]]]:
    requests: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length)
            try:
                parsed = json.loads(body)
            except ValueError:
                parsed = {}
            requests.append({"path": self.path, "payload": parsed})
            outcome = _behavior(parsed)
            if outcome is None:
                return
            status, content_type, payload = outcome
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port, requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _backend(port: int, **kwargs: Any) -> OpenAICompatibleModelBackend:
    return OpenAICompatibleModelBackend(
        base_url=f"http://127.0.0.1:{port}/v1",
        timeout=kwargs.pop("timeout", 2.0),
        **kwargs,
    )


def _record_model_call(
    store: SqliteStore,
    experiment_id: str,
    *,
    model_ref: str,
    request_id: str | None,
    cost_micro_usd: int | None,
    cost_basis: str | None,
    usage: dict[str, Any] | None,
    stop_reason: str | None,
) -> None:
    store.record_event(
        Event(
            experiment_id=experiment_id,
            kind="model_call",
            payload={
                "model_ref": model_ref,
                "request_id": request_id,
                "cost_micro_usd": cost_micro_usd,
                "cost_basis": cost_basis,
                "usage": usage,
                "stop_reason": stop_reason,
                "transport": _TRANSPORT,
            },
        )
    )


def _loopback_policy(port: int, **overrides: Any) -> LiveCallPolicy:
    base: dict[str, Any] = {
        "allow_model_download": True,
        "endpoint": f"https://127.0.0.1:{port}/v1",
        "model_ref": "model-a@v1",
        "budget_micro_usd": 1000,
        "data_scope": "approved",
        "approval_ref": "approval-1",
    }
    base.update(overrides)
    return LiveCallPolicy(**base)


# --- 1. normal response through the permit gate ------------------------------


def test_normal_response_passes_gate_and_persists_evidence(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    with _loopback_server() as (port, requests):
        decision = check_execution_permit(
            LiveCallPolicy(),
            plan_endpoint=f"http://127.0.0.1:{port}/v1",
            plan_model_ref="model-normal",
            now=1000.0,
        )
        assert decision.allowed is True
        assert decision.reason == "local_loopback_default"

        response = _backend(port).generate("hello", "model-normal")

        assert response.text == "ok"
        assert response.cost_micro_usd == 100
        assert response.cost_basis == "provider_reported_cost"
        assert response.request_id == "chatcmpl-normal"
        assert response.usage == {
            "prompt_tokens": 2,
            "completion_tokens": 1,
            "total_tokens": 3,
        }
        assert len(requests) == 1
        assert requests[0]["payload"]["model"] == "model-normal"

    store = SqliteStore(tmp_path / "f10.sqlite")
    try:
        _record_model_call(
            store,
            "f10-normal",
            model_ref=response.model_ref,
            request_id=response.request_id,
            cost_micro_usd=response.cost_micro_usd,
            cost_basis=response.cost_basis,
            usage=response.usage,
            stop_reason=None,
        )
        events = store.list_events("f10-normal")
        assert len(events) == 1
        assert events[0]["kind"] == "model_call"
        payload = events[0]["payload"]
        assert payload["request_id"] == "chatcmpl-normal"
        assert payload["cost_micro_usd"] == 100
        assert payload["transport"] == _TRANSPORT
        assert payload["stop_reason"] is None
    finally:
        store.close()


# --- 2. stream is unsupported: state unknown, no retry ------------------------


def test_stream_unsupported_is_state_unknown_without_retry(monkeypatch) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    with _loopback_server() as (port, requests):
        with pytest.raises(ModelBackendError) as raised:
            _backend(port).generate("hello", "model-stream")
        assert raised.value.retryable is False
        assert "state is unknown" in str(raised.value)
        # The backend has no stream support; the SSE response is rejected and
        # the single request is never retried (server-side count proves it).
        assert len(requests) == 1


# --- 3. tool call is rejected without fabrication -----------------------------


def test_tool_call_response_is_rejected_without_fabrication(monkeypatch) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    with _loopback_server() as (port, requests):
        with pytest.raises(ModelBackendError) as raised:
            _backend(port).generate("hello", "model-tool")
        assert raised.value.retryable is False
        assert "unsupported non-text" in str(raised.value)
        assert len(requests) == 1


# --- 4. usage preserved; pricing decides cost --------------------------------


def test_usage_is_preserved_and_pricing_determines_cost(monkeypatch) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    with _loopback_server() as (port, requests):
        unpriced = _backend(port).generate("hello", "model-usage")
        assert unpriced.cost_micro_usd is None
        assert unpriced.cost_basis == "provider_usage_unpriced"
        assert unpriced.usage == {
            "prompt_tokens": 5,
            "completion_tokens": 7,
            "total_tokens": 12,
        }

        priced = _backend(
            port, input_price_micro_usd_per_token=3, output_price_micro_usd_per_token=5
        ).generate("hello", "model-usage")
        assert priced.cost_micro_usd == 5 * 3 + 7 * 5
        assert priced.cost_basis == "configured_token_pricing"
        assert len(requests) == 2


# --- 5. timeout is state unknown and never retried ----------------------------


def test_timeout_is_state_unknown_and_never_retried(monkeypatch) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    with _loopback_server() as (port, requests):
        with pytest.raises(ModelBackendError) as raised:
            _backend(port, timeout=0.2).generate("hello", "model-slow")
        assert raised.value.retryable is False
        assert "model timeout; request state is unknown" in str(raised.value)
        # max_attempts defaults to 1: no blind retry reached the server.
        assert len(requests) == 1


# --- 6. model switch persists per-model cost and request id -------------------


def _runner_request(model_ref: str, key: str) -> ExecutionRequest:
    return ExecutionRequest(
        config_hash="c" * 64,
        task_revision="r1",
        environment_revision="env-1",
        idempotency_key=key,
        config={"model_ref": model_ref},
        task={"task_id": key, "revision": "r1", "prompt": "hello"},
    )


def test_model_switch_persists_per_model_cost_and_request_id(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    store = SqliteStore(tmp_path / "f10-switch.sqlite")
    try:
        with _loopback_server() as (port, requests):
            runner = ModelBackendRunner(
                _backend(port), workspace_root=tmp_path / "workspaces"
            )
            first = runner.run(_runner_request("model-a", "switch-a"))
            second = runner.run(_runner_request("model-b", "switch-b"))

            assert first.output["model_ref"] == "model-a"
            assert first.output["request_id"] == "chatcmpl-a"
            assert first.output["usage"]["total_tokens"] == 3
            assert first.cost_micro_usd == 100
            assert first.billing_state == "REPORTED"
            assert second.output["model_ref"] == "model-b"
            assert second.output["request_id"] == "chatcmpl-b"
            assert second.output["usage"]["total_tokens"] == 6
            assert second.cost_micro_usd == 250
            # One request per model; switching never duplicates or re-sends.
            assert [request["payload"]["model"] for request in requests] == [
                "model-a",
                "model-b",
            ]

        _record_model_call(
            store,
            "f10-switch",
            model_ref=first.output["model_ref"],
            request_id=first.output["request_id"],
            cost_micro_usd=first.cost_micro_usd,
            cost_basis=first.output["cost_basis"],
            usage=first.output["usage"],
            stop_reason=None,
        )
        _record_model_call(
            store,
            "f10-switch",
            model_ref=second.output["model_ref"],
            request_id=second.output["request_id"],
            cost_micro_usd=second.cost_micro_usd,
            cost_basis=second.output["cost_basis"],
            usage=second.output["usage"],
            stop_reason=None,
        )
        events = store.list_events("f10-switch")
        assert [event["payload"]["model_ref"] for event in events] == [
            "model-a",
            "model-b",
        ]
        assert [event["payload"]["cost_micro_usd"] for event in events] == [100, 250]
        assert [event["payload"]["request_id"] for event in events] == [
            "chatcmpl-a",
            "chatcmpl-b",
        ]
    finally:
        store.close()


# --- counter 1: expired permit ------------------------------------------------


def test_expired_permit_blocks_before_any_call(monkeypatch) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    with _loopback_server() as (port, requests):
        decision = check_execution_permit(
            _loopback_policy(port),
            plan_endpoint=f"http://127.0.0.1:{port}/v1",
            plan_model_ref="model-a@v1",
            estimated_cost_micro_usd=100,
            expires_at=999.0,
            now=1000.0,
        )
        assert decision.allowed is False
        assert decision.reason == "permit_expired"
        # Rejected before the call: the server-side counter stayed at zero.
        assert requests == []


# --- counter 2: insufficient budget -------------------------------------------


def test_insufficient_budget_blocks_before_any_call(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    with _loopback_server() as (port, requests):
        decision = check_execution_permit(
            _loopback_policy(port, budget_micro_usd=100),
            plan_endpoint=f"http://127.0.0.1:{port}/v1",
            plan_model_ref="model-a@v1",
            estimated_cost_micro_usd=200,
            now=1000.0,
        )
        assert decision.allowed is False
        assert decision.reason == "budget_insufficient"
        assert requests == []

    # The reservation boundary refuses the same refusal (F05 path).
    store = SqliteStore(tmp_path / "f10-budget.sqlite")
    try:
        store.create_experiment(
            experiment_id="f10-budget",
            baseline={"model_ref": "model-a"},
            candidate={"model_ref": "model-b"},
            budget_limit=100,
            quality_floor=0.5,
            tolerance=0.0,
            min_samples=1,
            baseline_quality=1.0,
            candidate_quality=1.0,
            details={},
        )
        with pytest.raises(BudgetError):
            store.reserve("f10-budget", 200)
    finally:
        store.close()


# --- counter 3: destination mismatch + default CLI restriction ----------------


def test_destination_mismatch_blocks_before_any_call(monkeypatch) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    with _loopback_server() as (port, requests):
        # model_ref does not match the permit.
        decision = check_execution_permit(
            _loopback_policy(port),
            plan_endpoint=f"http://127.0.0.1:{port}/v1",
            plan_model_ref="model-b@v2",
            now=1000.0,
        )
        assert decision.allowed is False
        assert decision.reason == "destination_mismatch"
        # Destination port does not match the permit.
        decision = check_execution_permit(
            _loopback_policy(port, endpoint=f"https://127.0.0.1:{port + 1}/v1"),
            plan_endpoint=f"http://127.0.0.1:{port}/v1",
            plan_model_ref="model-a@v1",
            now=1000.0,
        )
        assert decision.allowed is False
        assert decision.reason == "destination_mismatch"
        assert requests == []


# --- regression: default CLI restriction is preserved -------------------------


def test_default_policy_keeps_cli_restriction(monkeypatch) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    with _loopback_server() as (port, requests):
        state = LiveCallPolicy().validate()
        assert state["state"] == "disabled"
        assert state["execution_allowed"] is False
        assert state["live_call"] == "DISABLED"

        # External plan is refused by the gate even under a valid contract_only
        # policy: the gate never authorizes external execution (A15 path only).
        decision = check_execution_permit(
            _loopback_policy(port),
            plan_endpoint="https://api.example.invalid/v1",
            plan_model_ref="model-a@v1",
            now=1000.0,
        )
        assert decision.allowed is False
        assert decision.reason == "external_not_permitted"

        # The backend itself keeps the default allow_external=False restriction.
        with pytest.raises(ValueError, match="allow_external"):
            OpenAICompatibleModelBackend("https://api.example.invalid/v1")
        # An external opt-in may not point at loopback (policy layer).
        with pytest.raises(ValueError, match="non-loopback"):
            LiveCallPolicy(
                allow_external=True,
                endpoint="https://127.0.0.1:1/v1",
                model_ref="model-a@v1",
                budget_micro_usd=1,
                data_scope="approved",
                approval_ref="approval-1",
            ).validate()
        assert requests == []


# --- A06: timeout holds the reservation and never resends ---------------------


def test_timeout_holds_reservation_and_suppresses_resend(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    store = SqliteStore(tmp_path / "f10-a06.sqlite")
    try:
        store.create_experiment(
            experiment_id="f10-a06",
            baseline={"model_ref": "model-a"},
            candidate={"model_ref": "model-b"},
            budget_limit=1_000_000,
            quality_floor=0.5,
            tolerance=0.0,
            min_samples=1,
            baseline_quality=1.0,
            candidate_quality=1.0,
            details={},
        )
        request = ExecutionRequest(
            config_hash="c" * 64,
            task_revision="r1",
            environment_revision="env-1",
            idempotency_key="key-timeout",
            config={"model_ref": "model-a"},
            task={"task_id": "t1", "revision": "r1", "prompt": "hello"},
        )
        reservation_id = store.reserve_trial(
            experiment_id="f10-a06",
            amount_micro_usd=500_000,
            trial_id="trial-timeout",
            candidate_hash="c" * 64,
            task_revision="r1",
            environment_revision="env-1",
            attempt=1,
            idempotency_key="key-timeout",
            request=request,
        )
        timeout_intent = store.get_execution_intent("key-timeout")
        assert timeout_intent is not None
        assert timeout_intent.dispatch_state == "PENDING"

        with _loopback_server() as (port, requests):
            with pytest.raises(ModelBackendError) as raised:
                _backend(port, timeout=0.2).generate("hello", "model-slow")
            assert raised.value.retryable is False

            # Uncertain outcome: hold the reservation (F05 hold_unknown path),
            # mark the intent UNCERTAIN, and keep the request id on record.
            store.mark_execution_intent("key-timeout", "UNCERTAIN")
            store.hold_unknown(reservation_id, reason="model_timeout_state_unknown")
            _record_model_call(
                store,
                "f10-a06",
                model_ref="model-slow",
                request_id=None,  # no response was ever accepted
                cost_micro_usd=None,
                cost_basis=None,
                usage=None,
                stop_reason="timeout_state_unknown",
            )

            snapshot = store.budget_snapshot("f10-a06")
            assert snapshot["settled_total"] == 0
            assert snapshot["open_total"] == 500_000
            assert snapshot["unknown_reservations"] == [reservation_id]
            assert snapshot["open_reservations"] == [reservation_id]

            # No blind resend and no resend to a different model: the persisted
            # boundary (no outcome + intent != START_FAILED) blocks redispatch
            # through the real production guard, model-agnostic.
            assert store.get_execution("key-timeout") is None
            with pytest.raises(ExecutionReconciliationRequired):
                ensure_resumable_dispatch(store, "key-timeout")
            # The trial is still RUNNING (never downgraded to START_FAILED) and
            # the reservation was not released.
            trials = store.list_trials("f10-a06")
            assert trials[0]["status"] == "RUNNING"
            assert trials[0]["reservation_id"] == reservation_id

            # Exactly one request reached the server: the timeout attempt only.
            assert len(requests) == 1
            assert requests[0]["payload"]["model"] == "model-slow"

        events = store.list_events("f10-a06")
        assert events[0]["payload"]["stop_reason"] == "timeout_state_unknown"
        assert events[0]["payload"]["transport"] == _TRANSPORT
    finally:
        store.close()


# --- over-limit actual cost is recorded as debt, never truncated --------------


def test_over_limit_actual_cost_records_debt_without_truncation(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    store = SqliteStore(tmp_path / "f10-debt.sqlite")
    try:
        store.create_experiment(
            experiment_id="f10-debt",
            baseline={"model_ref": "model-a"},
            candidate={"model_ref": "model-over"},
            budget_limit=400,
            quality_floor=0.5,
            tolerance=0.0,
            min_samples=1,
            baseline_quality=1.0,
            candidate_quality=1.0,
            details={},
        )
        with _loopback_server() as (port, requests):
            backend = _backend(port)
            first = store.reserve_trial(
                experiment_id="f10-debt",
                amount_micro_usd=100,
                trial_id="trial-a",
                candidate_hash="c" * 64,
                task_revision="r1",
                environment_revision="env-1",
                attempt=1,
                idempotency_key="key-a",
            )
            response_a = backend.generate("hello", "model-a")
            assert response_a.cost_micro_usd == 100
            store.settle(first, response_a.cost_micro_usd)

            second = store.reserve_trial(
                experiment_id="f10-debt",
                amount_micro_usd=250,
                trial_id="trial-over",
                candidate_hash="c" * 64,
                task_revision="r1",
                environment_revision="env-1",
                attempt=1,
                idempotency_key="key-over",
            )
            response_over = backend.generate("hello", "model-over")
            assert response_over.cost_micro_usd == 320
            # Measured 320 against a 250 reservation inside a 400 budget: the
            # settlement is rejected and the 70 excess stays on the books.
            with pytest.raises(BudgetError):
                store.settle(second, response_over.cost_micro_usd)
            assert len(requests) == 2

        snapshot = store.budget_snapshot("f10-debt")
        assert snapshot["settled_total"] == 100
        assert snapshot["debt_total"] == 70
        assert snapshot["debts"] == {second: 70}
        assert snapshot["open_reservations"] == [second]
        # The open debt suppresses new reservations (no truncation, no loss).
        with pytest.raises(BudgetError):
            store.reserve("f10-debt", 100)
    finally:
        store.close()


# --- watchdog stop reason is persisted (no real process) ----------------------


def test_watchdog_gave_up_records_stop_reason(tmp_path) -> None:
    clock = [100.0]
    launched: list = []
    watchdog = ServiceWatchdog(
        tmp_path / "watch-state",
        [
            WatchTarget(
                "mock-model",
                "http://127.0.0.1:9/health",
                ("false",),
                max_restarts=1,
                base_backoff_seconds=10.0,
            )
        ],
        probe=lambda _url: False,
        start=launched.append,
        is_active=lambda _unit: False,
        clock=lambda: clock[0],
    )

    assert watchdog.check_once() == {"mock-model": "restarted"}
    assert launched == [("false",)]  # fake start: no real process was launched
    clock[0] += 11.0
    assert watchdog.check_once() == {"mock-model": "gave_up"}

    history = (tmp_path / "watch-state" / "history.jsonl").read_text(encoding="utf-8")
    records = [json.loads(line) for line in history.splitlines()]
    gave_up = [record for record in records if record["event"] == "gave_up"]
    assert len(gave_up) == 1
    assert "restart limit reached" in gave_up[0]["reason"]
