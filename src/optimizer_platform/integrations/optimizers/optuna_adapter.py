"""Optuna Ask/Tell adapter for the common Optimizer port.

The SDK is imported lazily.  Tests and applications can inject a study-like
object, while production use creates a real Optuna study only when requested.
A durable run (storage set, no injected study) does not create a study in
``__init__``: bootstrap binds it to the experiment through ``resume_study``
so a rebuild reopens the stored study instead of forking the history.
"""

from __future__ import annotations

import math
import sqlite3
import time
from typing import Any

from optimizer_platform.contracts.candidate import CandidateProposal, CandidateVersion
from optimizer_platform.contracts.capabilities import CAP_CONFIG_EXPORT, AdapterCapabilities
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.execution import CostBreakdown
from optimizer_platform.contracts.study import StudyBindingStore, StudyMissingError
from optimizer_platform.modules.optimization.domain import (
    reconcile_study_binding,
    search_spec_digest,
)


_PROTECTED_CONTEXT = {
    "hidden_tests",
    "test_split",
    "evaluator_revision",
    "quality_floor",
    "operator_policy",
}

# Bounded reconcile retries for concurrent storage bootstrap races.
_RESUME_ATTEMPTS = 5
_RESUME_BACKOFF_SECONDS = 0.05


def _is_concurrent_conflict(exc: BaseException, optuna: Any) -> bool:
    """True for races another initializer may still be winning.

    The SDK raises through SQLAlchemy, so the DBAPI error can be wrapped;
    match on the original sqlite3 error as well as the bare DBAPI types.
    Deterministic conflicts (spec mismatch, binding conflict) are not
    conflicts and must propagate.
    """

    if isinstance(exc, (sqlite3.IntegrityError, sqlite3.OperationalError, KeyError)):
        return True
    if type(exc).__name__ == "IntegrityError":
        original = getattr(exc, "orig", None)
        return original is None or isinstance(original, sqlite3.Error)
    duplicated = getattr(getattr(optuna, "exceptions", None), "DuplicatedStudyError", None)
    return isinstance(duplicated, type) and isinstance(exc, duplicated)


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
        self._storage = storage
        if study is None:
            if storage is None:
                # Ephemeral run: not resumable, keeps the in-memory behaviour.
                optuna = self._load_optuna()
                study = optuna.create_study(direction="maximize")
            else:
                # Durable run: bootstrap must call resume_study() before ask.
                study = None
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

    def _search_digest(self) -> str:
        return search_spec_digest(
            {
                "direction": "maximize",
                "parameter": self._parameter,
                "low": self._low,
                "high": self._high,
                "choices": list(self._choices) if self._choices else None,
            }
        )

    def resume_study(self, binding_store: StudyBindingStore, experiment_id: str) -> None:
        """Bind or reopen the durable study of this experiment.

        The stored spec decides ownership, never the name alone.  A mismatch
        raises SearchSpecMismatchError and a deleted bound study raises
        StudyMissingError; neither falls back to creating a replacement.
        An injected or ephemeral study has nothing to bind (no-op).

        Concurrent initializers may race inside the SDK's own storage
        bootstrap; the reconcile is retried with a bounded backoff so both
        processes converge on the winning binding instead of forking.
        """

        if self._study is not None or self._storage is None:
            return
        optuna = self._load_optuna()
        study_name = f"harness-{experiment_id}"
        digest = self._search_digest()
        last: BaseException | None = None
        for attempt in range(_RESUME_ATTEMPTS):
            try:
                self._bind_or_open_study(
                    optuna, binding_store, experiment_id, study_name, digest
                )
                return
            except Exception as exc:
                if not _is_concurrent_conflict(exc, optuna):
                    raise
                last = exc
                time.sleep(_RESUME_BACKOFF_SECONDS * (2**attempt))
        if isinstance(last, KeyError):
            raise StudyMissingError(
                f"bound study {study_name!r} is missing from {self._storage!r};"
                " refusing to recreate the search history"
            ) from last
        raise last  # type: ignore[misc]

    def _bind_or_open_study(
        self,
        optuna: Any,
        binding_store: StudyBindingStore,
        experiment_id: str,
        study_name: str,
        digest: str,
    ) -> None:
        binding = binding_store.get_study_binding(experiment_id, "optuna")
        if binding is not None:
            reconcile_study_binding(
                binding,
                study_name=study_name,
                storage_ref=self._storage,
                search_digest=digest,
            )
            self._study = optuna.load_study(
                study_name=binding.study_name, storage=binding.storage_ref
            )
            return
        binding = binding_store.bind_study(
            experiment_id,
            "optuna",
            storage_ref=self._storage,
            study_name=study_name,
            search_digest=digest,
            sdk_version=str(optuna.__version__),
        )
        # A concurrent initializer may have won with a different spec.
        reconcile_study_binding(
            binding,
            study_name=study_name,
            storage_ref=self._storage,
            search_digest=digest,
        )
        self._study = optuna.create_study(
            study_name=binding.study_name,
            storage=self._storage,
            direction="maximize",
            load_if_exists=True,
        )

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
        if self._study is None:
            raise RuntimeError(
                "durable Optuna study is not bound; call resume_study before ask"
            )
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
