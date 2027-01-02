"""P06 campaign loop: thin multi-candidate driver over the runner ports.

The loop owns only scheduling, budget stopping and ranking.  Execution,
independent evaluation, promotion and rollback remain the responsibility of
ExperimentRunner, the evaluator port and the registry — no duplicate
abstractions are introduced here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

from optimizer_platform.bootstrap.experiment_runner import ExperimentRunner, RunResult
from optimizer_platform.contracts.ports import (
    BudgetAccounting,
    CandidateRegistry,
    Evaluator,
    EventStore,
    ExperimentStore,
    HarnessRunner,
    Optimizer,
)
from optimizer_platform.modules.experiments.domain import BudgetError
from optimizer_platform.modules.optimization.domain import best_told_candidate


@dataclass(frozen=True)
class CampaignRecord:
    experiment_id: str
    result: RunResult | None = None
    error: str | None = None


@dataclass(frozen=True)
class CampaignOutcome:
    records: tuple[CampaignRecord, ...]
    ranking: tuple[tuple[float, int, str], ...]
    promoted_hash: str | None
    stopped_reason: str | None = None


def _told_ranking(store: Any, experiment_ids: tuple[str, ...]) -> list[tuple[float, int, str]]:
    entries: list[tuple[float, int, str]] = []
    for experiment_id in experiment_ids:
        list_bindings = getattr(store, "list_trial_bindings", None)
        if not callable(list_bindings):
            continue
        for binding in list_bindings(experiment_id):
            if binding.state != "TOLD":
                continue
            get_intent = getattr(store, "get_feedback_intent", None)
            intent = get_intent(binding.binding_id) if callable(get_intent) else None
            if intent is not None and intent.value is not None and binding.candidate_hash:
                entries.append((intent.value, int(binding.upstream_number or 0), binding.candidate_hash))
    entries.sort(key=lambda entry: (-entry[0], entry[1]))
    return entries


def run_campaign(
    store: ExperimentStore,
    *,
    experiment_ids: tuple[str, ...],
    runner: HarnessRunner,
    evaluator: Evaluator,
    optimizer: Optimizer,
    budget: BudgetAccounting | None = None,
    registry: CandidateRegistry | None = None,
    events: EventStore | None = None,
    max_candidates: int | None = None,
    make_optimizer: Any = None,
) -> CampaignOutcome:
    """Drive one ExperimentRunner trial per experiment id, in order.

    A durable optimizer is bound per experiment before the trial runs.  A
    budget error stops the campaign (never promotes); any other per-trial
    failure is recorded and scheduling continues; interruptions propagate.
    """

    store_obj: Any = store
    records: list[CampaignRecord] = []
    stopped: str | None = None
    ids = experiment_ids if max_candidates is None else experiment_ids[:max_candidates]
    for experiment_id in ids:
        if make_optimizer is not None:
            active_optimizer = make_optimizer(experiment_id)
        else:
            active_optimizer = optimizer
            resume = getattr(optimizer, "resume_study", None)
            if callable(resume):
                resume(store, experiment_id)  # type: ignore[arg-type]
        app = ExperimentRunner(
            store=store,
            runner=runner,
            evaluator=evaluator,
            optimizer=active_optimizer,
            budget=budget if budget is not None else cast(BudgetAccounting, store),
            registry=registry if registry is not None else cast(CandidateRegistry, store),
            events=events if events is not None else cast(EventStore, store),
        )
        try:
            spec = store.get_experiment(experiment_id)
            mode = spec.get("execution_mode") if spec else None
            result = app.run_executable(experiment_id) if mode == "executable" else app.run(experiment_id)
        except BudgetError:
            stopped = "budget_exhausted"
            records.append(CampaignRecord(experiment_id, error="budget_exhausted"))
            break
        except Exception as exc:  # per-trial failure: record, keep scheduling
            records.append(CampaignRecord(experiment_id, error=type(exc).__name__))
            continue
        records.append(CampaignRecord(experiment_id, result=result))
    ranking = _told_ranking(store_obj, ids)
    active = getattr(store_obj, "active", None)
    promoted = active() if callable(active) else None
    return CampaignOutcome(tuple(records), tuple(ranking), promoted, stopped)


__all__ = [
    "CampaignOutcome",
    "CampaignRecord",
    "best_told_candidate",
    "run_campaign",
]