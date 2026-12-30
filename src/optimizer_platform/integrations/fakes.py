"""Deterministic fake adapters for tests and the local demonstration.

These classes are deliberately not domain services.  They emulate external
behavior with explicit options and feedback; they do not implement real OSS
optimization or claim real model quality.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

from optimizer_platform.contracts.candidate import CandidateProposal, CandidateVersion
from optimizer_platform.contracts.capabilities import (
    ALL_CAPABILITIES,
    AdapterCapabilities,
)
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.execution import (
    NOT_APPLICABLE,
    CostBreakdown,
    ExecutionRequest,
    ExecutionResult,
)
from optimizer_platform.contracts.ports import ModelResponse


def _fake_cost(total_micro_usd: int | None) -> CostBreakdown:
    """Declare the legacy fake callback's target-agent-only cost explicitly."""

    if total_micro_usd is None:
        return CostBreakdown()
    return CostBreakdown(
        target_agent=total_micro_usd,
        candidate_generation=NOT_APPLICABLE,
        reflection=NOT_APPLICABLE,
        judge=NOT_APPLICABLE,
        retries=NOT_APPLICABLE,
        local_compute=NOT_APPLICABLE,
    )


_FAKE_ZERO_COST = _fake_cost(0)


class FakeModelBackend:
    """A deterministic model backend with explicit, optionally unknown cost."""

    def __init__(
        self, response_text: str = "ok", cost_micro_usd: int | None = None
    ) -> None:
        if cost_micro_usd is not None and cost_micro_usd < 0:
            raise ValueError("model cost must be non-negative or unknown")
        self._response_text = response_text
        self._cost_micro_usd = cost_micro_usd
        self.calls: list[tuple[str, str]] = []

    def capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities(ALL_CAPABILITIES)

    def generate(self, prompt: str, model_ref: str) -> ModelResponse:
        self.calls.append((prompt, model_ref))
        return ModelResponse(
            text=self._response_text,
            model_ref=model_ref,
            cost_micro_usd=self._cost_micro_usd,
        )


class _ControlledFakeOptimizer:
    """Select among explicit options using supplied numeric feedback.

    The feedback is test/operator input, not a claim of real optimization.  An
    option is tried at most once until a new optimizer instance is created.
    """

    source = "fake"

    def __init__(
        self,
        options: Sequence[dict[str, Any]],
        feedback: Sequence[float],
        cost_breakdown: CostBreakdown | None = _FAKE_ZERO_COST,
    ) -> None:
        if not options:
            raise ValueError("fake optimizer requires at least one option")
        if len(options) != len(feedback):
            raise ValueError("options and feedback must have equal lengths")
        if any(not math.isfinite(value) for value in feedback):
            raise ValueError("fake feedback must be finite")
        self._options = [dict(option) for option in options]
        self._feedback = list(feedback)
        self._cost_breakdown = cost_breakdown
        self._tried: set[int] = set()
        self.reports: list[EvaluationReport] = []

    def name(self) -> str:
        return self.source

    def capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities(ALL_CAPABILITIES)

    def editable_fields(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(key for option in self._options for key in option))

    def _validate_context(self, context: dict[str, Any]) -> None:
        forbidden = {
            "hidden_tests",
            "test_split",
            "evaluator_revision",
            "quality_floor",
            "operator_policy",
        }
        exposed = forbidden & set(context)
        if exposed:
            raise ValueError(
                f"optimizer context contains protected evidence: {sorted(exposed)}"
            )

    def ask(
        self, parent: CandidateVersion, context: dict[str, Any]
    ) -> CandidateProposal:
        self._validate_context(context)
        available = [
            index for index in range(len(self._options)) if index not in self._tried
        ]
        if not available:
            raise RuntimeError("no untried fake optimizer options")
        # Stable tie breaking by original option order.
        selected = max(available, key=lambda index: (self._feedback[index], -index))
        option = self._options[selected]
        self._tried.add(selected)
        return CandidateProposal(
            optimizer_source=self.source,
            parent_hash=parent.hash,
            changed_fields=tuple(option),
            config_diff=option,
            required_capabilities=frozenset(),
            cost_breakdown=self._cost_breakdown,
        )

    def tell(self, proposal: CandidateProposal, report: EvaluationReport) -> None:
        self.reports.append(report)
        for index, option in enumerate(self._options):
            if dict(option) == proposal.to_payload() and report.quality is not None:
                if not math.isfinite(report.quality):
                    raise ValueError("report quality must be finite")
                self._feedback[index] = report.quality
                break


class FakeOptimizerA(_ControlledFakeOptimizer):
    """Fake prompt-oriented adapter used for interchangeability tests."""

    source = "fake_optimizer_a"


class FakeOptimizerB(_ControlledFakeOptimizer):
    """Fake reasoning-oriented adapter used for interchangeability tests."""

    source = "fake_optimizer_b"


# Descriptive aliases for callers that prefer explicit deterministic names.
DeterministicFakeOptimizerA = FakeOptimizerA
DeterministicFakeOptimizerB = FakeOptimizerB


class FakeRunner:
    """Deterministic HarnessRunner fake with optional legacy callback support.

    ``results_by_hash`` is explicit scripted evidence.  Uncertain results are
    cached too, so a restart does not silently repeat an external call whose
    outcome is still being reconciled.
    """

    def __init__(
        self,
        results_by_hash: dict[str, ExecutionResult] | None = None,
        default_result: ExecutionResult | None = None,
    ) -> None:
        self._results_by_hash = dict(results_by_hash or {})
        self._default_result = default_result
        self._completed: dict[str, ExecutionResult] = {}
        self.call_count = 0
        self.calls: list[ExecutionRequest] = []

    def capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities(ALL_CAPABILITIES)

    def run(self, request: ExecutionRequest | str, fn=None) -> ExecutionResult:
        if fn is not None:
            key = str(request)
            if key in self._completed:
                return self._completed[key]
            self.call_count += 1
            output, cost = fn()
            result = ExecutionResult(
                terminal_status="SUCCEEDED",
                cost_breakdown=_fake_cost(cost),
                output=output,
                idempotency_key=key,
            )
            self._completed[key] = result
            return result
        if not isinstance(request, ExecutionRequest):
            raise TypeError("run expects an ExecutionRequest or a legacy callback")
        key = request.idempotency_key
        if key in self._completed:
            return self._completed[key]
        self.call_count += 1
        self.calls.append(request)
        scripted = self._results_by_hash.get(request.config_hash, self._default_result)
        if scripted is None:
            raise KeyError(f"no fake execution scripted for {request.config_hash}")
        result = ExecutionResult(
            config_hash=request.config_hash,
            task_revision=request.task_revision,
            environment_revision=request.environment_revision,
            terminal_status=scripted.terminal_status,
            evidence_refs=scripted.evidence_refs,
            cost_breakdown=scripted.cost_breakdown,
            output=scripted.output,
            idempotency_key=key,
            reservation_id=request.reservation_id,
            execution_state=scripted.execution_state,
            billing_state=scripted.billing_state,
        )
        self._completed[key] = result
        return result


FakeHarnessRunner = FakeRunner
