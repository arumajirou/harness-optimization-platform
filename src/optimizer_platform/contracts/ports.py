"""Boundary ports shared by application services.

This module contains only serializable DTOs and Python protocols.  SDK-specific
adapters and fake implementations live under ``integrations`` or ``bootstrap``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from optimizer_platform.contracts.billing import BillingReport
from optimizer_platform.contracts.candidate import CandidateProposal, CandidateVersion
from optimizer_platform.contracts.capabilities import AdapterCapabilities
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.events import Event
from optimizer_platform.contracts.execution import ExecutionRequest, ExecutionResult
from optimizer_platform.contracts.provenance import CallRecord
from optimizer_platform.contracts.sandbox import SandboxRequest, SandboxResult
from optimizer_platform.contracts.telemetry import TelemetryResult
from optimizer_platform.contracts.training import TrainingRequest, TrainingResult
from optimizer_platform.contracts.verification import (
    VerificationRequest,
    VerificationResult,
)


@dataclass(frozen=True)
class ToolCall:
    """A tool (function) call requested by the model, reported as-is.

    ``arguments`` is the raw JSON string exactly as the provider streamed it
    (index-ordered fragments concatenated verbatim).  The backend never parses,
    completes, repairs, or invents arguments and never fabricates a tool
    result: execution of the call is out of scope for this boundary.

    debt2 contract addition (F10 unresolved "tool call execution"): additive,
    backward-compatible optional field on :class:`ModelResponse`.
    """

    id: str | None = None
    name: str | None = None
    arguments: str = ""


@dataclass(frozen=True)
class ModelResponse:
    text: str
    model_ref: str
    cost_micro_usd: int | None = None
    usage: dict[str, Any] | None = None
    cost_basis: str | None = None
    request_id: str | None = None
    # debt2 contract additions (F10 unresolved "stream + tool call"): additive,
    # backward-compatible optional fields defaulting to None.  Populated by the
    # SSE streaming path; the non-streaming path leaves them None.
    tool_calls: tuple[ToolCall, ...] | None = None
    finish_reason: str | None = None


@runtime_checkable
class ArtifactStore(Protocol):
    def put(self, payload: bytes) -> str: ...
    def get(self, reference: str) -> bytes: ...


@runtime_checkable
class ProvenanceStore(Protocol):
    def append(self, record: CallRecord) -> None: ...


@runtime_checkable
class BillingReconciliation(Protocol):
    def reconcile(self, report: BillingReport) -> None: ...


@runtime_checkable
class ModelBackend(Protocol):
    def capabilities(self) -> AdapterCapabilities: ...
    def generate(self, prompt: str, model_ref: str) -> ModelResponse: ...


@runtime_checkable
class Sandbox(Protocol):
    def capabilities(self) -> AdapterCapabilities: ...
    def run(
        self, request: SandboxRequest | ExecutionRequest
    ) -> SandboxResult | ExecutionResult: ...


@runtime_checkable
class Verifier(Protocol):
    def capabilities(self) -> AdapterCapabilities: ...
    def verify(self, request: VerificationRequest) -> VerificationResult: ...


@runtime_checkable
class HarnessRunner(Protocol):
    def capabilities(self) -> AdapterCapabilities: ...
    def run(self, request: ExecutionRequest) -> ExecutionResult: ...


@runtime_checkable
class Optimizer(Protocol):
    def name(self) -> str: ...
    def capabilities(self) -> AdapterCapabilities: ...
    def ask(
        self, parent: CandidateVersion, context: dict[str, Any]
    ) -> CandidateProposal: ...
    def tell(self, proposal: CandidateProposal, report: EvaluationReport) -> None: ...


@runtime_checkable
class Evaluator(Protocol):
    def evaluate(
        self,
        baseline: ExecutionResult,
        candidate: ExecutionResult,
        policy: Any,
    ) -> EvaluationReport: ...


@runtime_checkable
class BudgetAccounting(Protocol):
    def reserve(self, experiment_id: str, amount_micro_usd: int) -> str: ...
    def settle(self, reservation_id: str, actual_micro_usd: int | None) -> None: ...
    def hold_unknown(
        self, reservation_id: str, reason: str = "unknown_billing"
    ) -> None: ...
    def snapshot(self, experiment_id: str) -> dict[str, Any]: ...


@runtime_checkable
class CandidateRegistry(Protocol):
    def register(self, version: CandidateVersion) -> str: ...
    def get(self, content_hash: str) -> CandidateVersion | None: ...
    def active(self) -> str | None: ...


@runtime_checkable
class EventStore(Protocol):
    def append(self, event: Event) -> None: ...


@runtime_checkable
class ExperimentStore(Protocol):
    """Persistence port used by the application service, not a concrete DB type."""

    def get_experiment(self, experiment_id: str) -> dict[str, Any] | None: ...
    def list_trials(self, experiment_id: str) -> list[dict[str, Any]]: ...
    def completed_idempotency_keys(self, experiment_id: str) -> set[str]: ...
    def insert_trial(self, *args: Any, **kwargs: Any) -> None: ...
    def finalize_trial(
        self, trial_id: str, status: str, actual_cost: int | None
    ) -> None: ...
    def record_event(self, event: Event) -> None: ...


@runtime_checkable
class Telemetry(Protocol):
    def capabilities(self) -> AdapterCapabilities: ...
    def record(self, event: Event) -> TelemetryResult: ...


@runtime_checkable
class Training(Protocol):
    def capabilities(self) -> AdapterCapabilities: ...
    def start(self, request: TrainingRequest) -> TrainingResult: ...


@runtime_checkable
class TelemetrySink(Protocol):
    """Legacy event-sink boundary retained for executable integrations."""

    def append(self, event: Event) -> None: ...


@runtime_checkable
class TrainingPort(Protocol):
    """Legacy training boundary; never part of the MVP promotion path."""

    def submit(self, config: dict[str, Any]) -> str: ...
    def status(self, job_id: str) -> dict[str, Any]: ...
    def checkpoint(self, job_id: str) -> str: ...
