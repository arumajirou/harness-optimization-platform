"""Optuna ask/tell adapter with an injected study and no required SDK import."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from optimizer_platform.contracts.candidate import (
    ALLOWED_SEARCH_FIELDS,
    PROTECTED_FIELDS,
    CandidateProposal,
    CandidateVersion,
)
from optimizer_platform.contracts.capabilities import AdapterCapabilities
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.execution import CostBreakdown


class OptunaOptimizer:
    """Translate Optuna trial values into the platform's immutable proposal."""

    def __init__(self, study: Any, search_space: Mapping[str, Mapping[str, Any]]) -> None:
        if not isinstance(search_space, Mapping) or not search_space:
            raise ValueError("search_space must be a non-empty mapping")
        self._study = study
        self._search_space: dict[str, dict[str, Any]] = {}
        self._trials: dict[int, Any] = {}
        for field, raw_spec in search_space.items():
            if field not in ALLOWED_SEARCH_FIELDS or field in PROTECTED_FIELDS:
                raise ValueError(f"field is not searchable: {field}")
            if not isinstance(raw_spec, Mapping):
                raise ValueError("search space entries must be mappings")  # noqa: TRY004
            spec = dict(raw_spec)
            kind = spec.get("type")
            if kind == "categorical":
                choices = spec.get("choices")
                if isinstance(choices, (str, bytes)) or not choices:
                    raise ValueError("categorical choices must be a non-empty sequence")
                spec["choices"] = tuple(choices)
            elif kind in {"float", "int"}:
                low, high = spec.get("low"), spec.get("high")
                if any(
                    isinstance(boundary, bool)
                    or not isinstance(boundary, (int, float))
                    or not math.isfinite(boundary)
                    for boundary in (low, high)
                ):
                    raise ValueError(f"invalid {kind} search space bounds")
                if isinstance(low, (int, float)) and isinstance(high, (int, float)) and low > high:
                    raise ValueError(f"invalid {kind} search space bounds")
                if kind == "int" and (
                    not isinstance(low, int) or not isinstance(high, int)
                ):
                    raise ValueError("int search space bounds must be integers")
            else:
                raise ValueError("search space type must be categorical, float, or int")
            self._search_space[field] = spec

    def name(self) -> str:
        return "optuna"

    def capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities()

    def ask(self, parent: CandidateVersion, context: dict[str, Any]) -> CandidateProposal:
        protected = PROTECTED_FIELDS & set(context)
        if protected:
            raise ValueError(f"optimizer context contains protected fields: {sorted(protected)}")
        trial = self._study.ask()
        config_diff: dict[str, Any] = {}
        for field, spec in self._search_space.items():
            kind = spec["type"]
            if kind == "categorical":
                value = trial.suggest_categorical(field, spec["choices"])
            elif kind == "float":
                value = trial.suggest_float(field, spec["low"], spec["high"])
            else:
                value = trial.suggest_int(field, spec["low"], spec["high"])
            config_diff[field] = value
        proposal = CandidateProposal(
            optimizer_source=self.name(),
            parent_hash=parent.hash,
            changed_fields=tuple(config_diff),
            config_diff=config_diff,
            required_capabilities=frozenset(),
            cost_breakdown=CostBreakdown(),
        )
        self._trials[id(proposal)] = trial
        return proposal

    def tell(self, proposal: CandidateProposal, report: EvaluationReport) -> None:
        value = report.quality
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ValueError("quality must be a finite number before telling Optuna")
        try:
            trial = self._trials[id(proposal)]
        except KeyError:
            raise ValueError("proposal was not created by this optimizer") from None
        self._study.tell(trial, float(value))
