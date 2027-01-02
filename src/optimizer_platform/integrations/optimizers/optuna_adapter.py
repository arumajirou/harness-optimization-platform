"""Optuna Ask/Tell adapter for the common Optimizer port.

The SDK is imported lazily.  Tests and applications can inject a study-like
object, while production use creates a real Optuna study only when requested.
"""

from __future__ import annotations

import math
from typing import Any

from optimizer_platform.contracts.candidate import CandidateProposal, CandidateVersion
from optimizer_platform.contracts.capabilities import (
    CAP_CONFIG_EXPORT,
    AdapterCapabilities,
)
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.execution import CostBreakdown

_PROTECTED_CONTEXT = {
    "hidden_tests",
    "test_split",
    "evaluator_revision",
    "quality_floor",
    "operator_policy",
}


class OptunaOptimizer:
    """Map one numeric harness setting to Optuna Ask/Tell trials."""

    def __init__(
        self,
        *,
        study: Any | None = None,
        storage: str | None = None,
        parameter: str = "reasoning_policy",
        low: int = 1,
        high: int = 8,
        choices: list[str] | tuple[str, ...] | None = None,
        cost_breakdown: CostBreakdown | None = None,
    ) -> None:
        if parameter not in {"reasoning_policy", "retry_policy", "model_ref"}:
            raise ValueError(f"unsupported Optuna parameter surface: {parameter}")
        if parameter == "model_ref":
            if not choices or any(not isinstance(choice, str) or not choice for choice in choices) or len(set(choices)) != len(choices):
                raise ValueError("model_ref choices must be non-empty unique strings")
            self._choices = tuple(choices)
        else:
            self._choices = ()
        if (
            isinstance(low, bool)
            or isinstance(high, bool)
            or not isinstance(low, int)
            or not isinstance(high, int)
            or low < 1
            or high < low
        ):
            raise ValueError("Optuna bounds must be positive integers with low <= high")
        self._parameter = parameter
        self._low = low
        self._high = high
        self._cost_breakdown = cost_breakdown
        self._pending: list[tuple[Any, CandidateProposal]] = []
        self._last_parent: CandidateVersion | None = None
        self._last_proposal: CandidateProposal | None = None
        if study is None:
            optuna = self._load_optuna()
            study = optuna.create_study(direction="maximize", storage=storage)
        self._study = study

    @staticmethod
    def _load_optuna():
        try:
            import optuna
        except ImportError as exc:  # pragma: no cover - depends on optional extra
            raise RuntimeError(
                "Optuna is not installed; install the pinned 'optuna' optional extra"
            ) from exc
        return optuna

    def name(self) -> str:
        return "optuna"

    def capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities(frozenset({CAP_CONFIG_EXPORT}))

    def editable_fields(self) -> tuple[str, ...]:
        return (self._parameter,)

    def _validate_context(self, context: dict[str, Any]) -> None:
        exposed = _PROTECTED_CONTEXT & set(context)
        if exposed or context.get("split") == "test":
            raise ValueError(f"optimizer context contains protected evidence: {sorted(exposed)}")

    def ask(self, parent: CandidateVersion, context: dict[str, Any]) -> CandidateProposal:
        self._validate_context(context)
        trial = self._study.ask()
        if self._parameter == "model_ref":
            value = trial.suggest_categorical("model_ref", list(self._choices))
            config_diff = {self._parameter: value}
        else:
            parameter_name = "budget" if self._parameter == "reasoning_policy" else "max_attempts"
            value = trial.suggest_int(parameter_name, self._low, self._high)
            current = parent.to_payload().get(self._parameter, {})
            if not isinstance(current, dict):
                current = {}
            updated = dict(current)
            updated[parameter_name] = value
            config_diff = {self._parameter: updated}
        proposal = CandidateProposal(
            optimizer_source="optuna",
            parent_hash=parent.hash,
            changed_fields=(self._parameter,),
            config_diff=config_diff,
            required_capabilities=frozenset(),
            cost_breakdown=self._cost_breakdown,
        )
        self._pending.append((trial, proposal))
        self._last_parent = parent
        self._last_proposal = proposal
        return proposal

    def _failure_state(self):
        try:
            from optuna.trial import TrialState
        except ImportError:
            return "FAIL"
        return TrialState.FAIL

    def tell(self, proposal: CandidateProposal, report: EvaluationReport) -> None:
        pending = next(
            (item for item in reversed(self._pending) if item[1] == proposal),
            None,
        )
        if pending is None:
            raise ValueError("Optuna proposal is not pending")
        trial, _ = pending
        quality = report.quality
        if report.gate_status == "INCONCLUSIVE" or quality is None or not math.isfinite(quality):
            self._study.tell(trial, state=self._failure_state())
            self._pending.remove((trial, proposal))
            return
        self._study.tell(trial, float(quality))
        self._pending.remove((trial, proposal))

    def export_config(self) -> dict[str, Any]:
        """Export a complete candidate config for lossless re-import."""

        best = getattr(self._study, "best_params", {})
        if self._last_parent is None or self._last_proposal is None:
            return {}
        config = self._last_parent.to_payload()
        config.update(self._last_proposal.to_payload())
        return {
            "adapter_id": "optuna",
            "parameter": self._parameter,
            "config": config,
            "best_params": dict(best) if best else {},
        }
