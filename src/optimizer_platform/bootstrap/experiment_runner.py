"""Application service for port-based experiment execution and recovery."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, cast

from optimizer_platform.contracts.candidate import CandidateVersion
from optimizer_platform.contracts.evaluation import (
    EvaluationEvidence,
    EvaluationReport,
    PairedTaskOutcome,
)
from optimizer_platform.contracts.events import Event
from optimizer_platform.contracts.execution import (
    COST_CATEGORIES,
    NOT_APPLICABLE,
    CostBreakdown,
    ExecutionNotStarted,
    ExecutionReconciliationRequired,
    ExecutionRequest,
    ExecutionResult,
    redact_config,
)
from optimizer_platform.contracts.ports import (
    BudgetAccounting,
    CandidateRegistry,
    Evaluator,
    EventStore,
    ExperimentStore,
    HarnessRunner,
    Optimizer,
)
from optimizer_platform.contracts.reconciliation import (
    ReconciliationOutcome,
    TrialBindingStore,
    TrialReconciler,
)
from optimizer_platform.modules.evaluation.domain import GatePolicy
from optimizer_platform.modules.optimization.domain import compose_candidate
from optimizer_platform.modules.tasks.domain import select_tasks_for_config

SAMPLE_COUNT = 10
MAX_START_ATTEMPTS = 3


def ensure_resumable_dispatch(store: Any, idempotency_key: str) -> ExecutionResult | None:
    """Persisted-boundary guard against blind redispatch (A06).

    Returns the persisted outcome when one exists.  When no outcome is
    persisted and an execution intent exists in any state other than
    START_FAILED, the previous dispatch may have been accepted upstream:
    raise ExecutionReconciliationRequired so the caller reconciles instead
    of redispatching -- never with a different model either.
    """
    get_execution = getattr(store, "get_execution", None)
    result = get_execution(idempotency_key) if callable(get_execution) else None
    if result is not None and result.idempotency_key != idempotency_key:
        raise ValueError("persisted execution idempotency key mismatch")
    if result is not None:
        return result
    get_intent = getattr(store, "get_execution_intent", None)
    intent = get_intent(idempotency_key) if callable(get_intent) else None
    if intent is not None and intent.dispatch_state != "START_FAILED":
        raise ExecutionReconciliationRequired(idempotency_key)
    return None


@dataclass(frozen=True)
class RunResult:
    gate_status: str
    reasons: tuple[str, ...]
    resumed: bool
    candidate_hash: str | None = None
    promoted: bool = False
    rolled_back_to: str | None = None
    report: EvaluationReport | None = None


class ExperimentRunner:
    """Orchestrate the application flow using ports, never concrete fakes."""

    def __init__(
        self,
        store: ExperimentStore,
        runner: HarnessRunner,
        evaluator: Evaluator,
        optimizer: Optimizer | None = None,
        budget: BudgetAccounting | None = None,
        registry: CandidateRegistry | None = None,
        events: EventStore | None = None,
    ) -> None:
        self.store = store
        self.runner = runner
        self.evaluator = evaluator
        self.optimizer = optimizer
        # debt3: the port fallback deliberately reuses the store object (duck
        # typing); the casts are runtime no-ops that declare the intended port
        # types.  A concrete store lacking a method still raises AttributeError
        # exactly as before (some call sites swallow it best-effort).
        self.budget: BudgetAccounting = (
            budget if budget is not None else cast(BudgetAccounting, store)
        )
        self.registry: CandidateRegistry = (
            registry if registry is not None else cast(CandidateRegistry, store)
        )
        self.events: EventStore = (
            events if events is not None else cast(EventStore, store)
        )

    def _policy(self, spec: dict[str, Any]) -> GatePolicy:
        return GatePolicy(
            quality_floor=spec["quality_floor"],
            tolerance=spec.get("tolerance", 0.0),
            min_samples=spec["min_samples"],
            confidence_level=spec.get("confidence_level", 0.95),
            min_cost_reduction=spec.get("min_cost_reduction", 0.0),
            cost_metric=spec.get("cost_metric", "total_usd_per_successful_task"),
        )

    def _candidate(self, spec: dict[str, Any], side: str) -> CandidateVersion:
        hash_key = f"{side}_hash"
        config = spec.get(f"{side}_config")
        if config is None:
            version = self.registry.get(spec[hash_key])  # type: ignore[attr-defined]
            if version is None:
                raise ValueError(f"missing {side} candidate configuration")
            return version
        version = CandidateVersion(config=config)
        if version.hash != spec[hash_key]:
            raise ValueError(f"{side} candidate hash does not match stored config")
        self.registry.register(version)  # type: ignore[attr-defined]
        return version

    def _cost(self, value: Any) -> CostBreakdown:
        if isinstance(value, CostBreakdown):
            return value
        if isinstance(value, dict):
            if set(value) != set(CostBreakdown.__dataclass_fields__):
                raise ValueError("cost breakdown must explicitly cover every category")
            return CostBreakdown(**value)
        if value is None:
            return CostBreakdown(target_agent=None)
        return CostBreakdown(
            target_agent=value,
            candidate_generation=NOT_APPLICABLE,
            reflection=NOT_APPLICABLE,
            judge=NOT_APPLICABLE,
            retries=NOT_APPLICABLE,
            local_compute=NOT_APPLICABLE,
        )

    def _authoritative_result(
        self,
        result: ExecutionResult,
        baseline: CandidateVersion,
        candidate: CandidateVersion,
        *,
        task_revision: str,
        environment_revision: str,
        idempotency_key: str,
        reservation_id: str | None = None,
        verifier_revision: str | None = None,
    ) -> ExecutionResult:
        """Bind an adapter result to the durable request identity.

        Missing identity is filled from the request.  A conflicting identity is
        never overwritten: the caller must hold the result for reconciliation.
        Evidence metadata is filled only at the envelope level; missing task
        revisions or verifier verdicts remain missing and fail evaluation.
        """

        for field, expected in (
            ("config_hash", candidate.hash),
            ("task_revision", task_revision),
            ("environment_revision", environment_revision),
            ("idempotency_key", idempotency_key),
        ):
            actual = getattr(result, field)
            if actual and actual != expected:
                raise ValueError(f"execution {field} mismatch")
        if reservation_id is not None and result.reservation_id and result.reservation_id != reservation_id:
            raise ValueError("execution reservation mismatch")
        expected_verifier_revision = verifier_revision or result.verifier_revision
        if (
            expected_verifier_revision
            and result.verifier_revision
            and result.verifier_revision != expected_verifier_revision
        ):
            raise ValueError("execution verifier_revision mismatch")

        key = idempotency_key
        output = result.output
        if isinstance(output, EvaluationEvidence):
            output = EvaluationEvidence(
                pairs=output.pairs,
                task_revision=output.task_revision or task_revision,
                environment_revision=output.environment_revision or environment_revision,
                baseline_hash=output.baseline_hash or baseline.hash,
                candidate_hash=output.candidate_hash or candidate.hash,
                evidence_id=output.evidence_id or key,
            )
        elif isinstance(output, dict) and ("pairs" in output or "paired_outcomes" in output):
            output = dict(output)
            # JSON serialization retains dataclass fields whose value is None.
            # Treat those nulls as missing metadata, but never overwrite a
            # conflicting non-null value supplied by the adapter.
            for field, expected_value in (
                ("task_revision", task_revision),
                ("environment_revision", environment_revision),
                ("baseline_hash", baseline.hash),
                ("candidate_hash", candidate.hash),
                ("evidence_id", key),
            ):
                if output.get(field) is None:
                    output[field] = expected_value
        evidence_refs = result.evidence_refs or ((key,) if key else ())
        return replace(
            result,
            config_hash=candidate.hash,
            task_revision=task_revision,
            environment_revision=environment_revision,
            idempotency_key=key,
            reservation_id=reservation_id or result.reservation_id,
            output=output,
            evidence_refs=evidence_refs,
            config=redact_config(
                result.config if result.config is not None else candidate.to_payload()
            ),
            verifier_revision=expected_verifier_revision,
        )

    def _baseline_result(self, spec: dict[str, Any], baseline: CandidateVersion) -> ExecutionResult:
        task_revision = spec.get("task_revision", "r1")
        environment_revision = spec.get("environment_revision", "fake-env")
        key = f"baseline:{baseline.hash}:{task_revision}"
        supplied = spec.get("baseline_execution")
        if isinstance(supplied, ExecutionResult):
            result = supplied
        elif isinstance(supplied, dict):
            values = dict(supplied)
            values["cost_breakdown"] = self._cost(values.get("cost_breakdown"))
            result = ExecutionResult(**values)
        else:
            result = ExecutionResult(
                output=spec.get("baseline_outcomes", ()),
                cost_breakdown=self._cost(spec.get("baseline_cost")),
            )
        return self._authoritative_result(
            result,
            baseline,
            baseline,
            task_revision=task_revision,
            environment_revision=environment_revision,
            idempotency_key=key,
        )

    def _event(self, experiment_id: str, kind: str, payload: dict[str, Any]) -> None:
        # Telemetry is best-effort and must not roll back a business transaction.
        try:
            self.events.append(Event(experiment_id=experiment_id, kind=kind, payload=payload))  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            return

    def _trial_for_key(self, experiment_id: str, key: str) -> dict[str, Any] | None:
        for trial in self.store.list_trials(experiment_id):
            if trial["idempotency_key"] == key:
                return trial
        return None

    @staticmethod
    def _reservation_reference(
        trial: dict[str, Any], result: ExecutionResult
    ) -> str | None:
        trial_reference = trial.get("reservation_id")
        result_reference = result.reservation_id
        if (
            trial_reference
            and result_reference
            and trial_reference != result_reference
        ):
            raise ValueError("execution reservation mismatch")
        return trial_reference or result_reference

    def _result_from_report(
        self,
        report: EvaluationReport | None,
        resumed: bool,
        candidate: CandidateVersion,
        promoted: bool = False,
    ) -> RunResult:
        if report is None:
            return RunResult("INCONCLUSIVE", ("evaluation_evidence_missing",), resumed, candidate.hash)
        return RunResult(
            report.gate_status,
            report.reasons,
            resumed,
            candidate.hash,
            promoted=promoted,
            report=report,
        )

    def _save_execution(self, experiment_id: str, result: ExecutionResult) -> None:
        method = getattr(self.store, "save_execution", None)
        if method is not None:
            method(experiment_id, result)

    def _save_evaluation(self, experiment_id: str, candidate_hash: str, report: EvaluationReport) -> None:
        if report.candidate_hash not in (None, candidate_hash):
            raise ValueError("evaluation candidate hash mismatch")
        if report.gate_status == "PASS" and report.candidate_hash != candidate_hash:
            raise ValueError("PASS evaluation requires the exact candidate identity")
        method = getattr(self.store, "save_evaluation", None)
        if method is not None:
            method(experiment_id, candidate_hash, replace(report, experiment_id=experiment_id))

    def _get_evaluation(self, experiment_id: str, candidate_hash: str) -> EvaluationReport | None:
        method = getattr(self.store, "get_evaluation", None)
        return method(experiment_id, candidate_hash) if method is not None else None

    def _get_execution(self, experiment_id: str, idempotency_key: str) -> ExecutionResult | None:
        method = getattr(self.store, "get_execution", None)
        if method is None:
            return None
        result = method(idempotency_key)
        if result is not None and result.idempotency_key != idempotency_key:
            raise ValueError("persisted execution idempotency key mismatch")
        return result

    def _evaluate_without_call(
        self, spec: dict[str, Any], baseline: CandidateVersion, candidate: CandidateVersion
    ) -> EvaluationReport:
        baseline_result = self._baseline_result(spec, baseline)
        output: Any = spec.get("candidate_outcomes")
        if spec.get("paired_outcomes") is not None:
            pairs = tuple(
                PairedTaskOutcome(**pair) if isinstance(pair, dict) else pair
                for pair in spec["paired_outcomes"]
            )
            output = EvaluationEvidence(pairs)
        task_revision = spec.get("task_revision", "r1")
        environment_revision = spec.get("environment_revision", "fake-env")
        key = f"{spec['experiment_id']}:{candidate.hash}:{task_revision}:{spec.get('attempt', 1)}"
        candidate_result = self._authoritative_result(
            ExecutionResult(
                output=output,
                cost_breakdown=self._cost(spec.get("candidate_cost")),
            ),
            baseline,
            candidate,
            task_revision=task_revision,
            environment_revision=environment_revision,
            idempotency_key=key,
        )
        return self.evaluator.evaluate(baseline_result, candidate_result, self._policy(spec))

    def _uncertain(
        self,
        spec: dict[str, Any],
        candidate_hash: str,
        trial_id: str,
        reservation_id: str,
        result: ExecutionResult | None,
        status: str,
        reasons: tuple[str, ...],
    ) -> RunResult:
        if result is not None:
            self._save_execution(spec["experiment_id"], result)
        try:
            self.budget.hold_unknown(reservation_id)
        except Exception:  # noqa: S110, BLE001
            pass
        self.store.finalize_trial(trial_id, status, result.cost_micro_usd if result else None)
        report = EvaluationReport(
            gate_status="INCONCLUSIVE",
            reasons=reasons,
            candidate_cost=result.cost_breakdown if result else None,
        )
        self._save_evaluation(spec["experiment_id"], candidate_hash, report)
        self._event(spec["experiment_id"], "reconciliation_required", {"trial_id": trial_id, "reasons": reasons})
        return RunResult("INCONCLUSIVE", reasons, False, candidate_hash, report=report)

    def _prepare(self) -> None:
        """Let the runner bring up its backend before anything is reserved."""

        prepare = getattr(self.runner, "prepare", None)
        if callable(prepare):
            prepare()

    def _not_started(
        self, experiment_id: str, candidate: CandidateVersion, error: ExecutionNotStarted, resumed: bool
    ) -> RunResult:
        self._event(experiment_id, "execution_start_failed", {"error": str(error)})
        return RunResult("INCONCLUSIVE", ("execution_not_started",), resumed, candidate.hash)

    def _expected_generation(self) -> int:
        deployment_method = getattr(self.registry, "deployment", None)
        if deployment_method is not None:
            return deployment_method().generation
        load_method = getattr(self.store, "load_deployment", None)
        if load_method is not None:
            return load_method().generation
        return 0

    def _promotion_needs_recovery(self, candidate: CandidateVersion) -> bool:
        """Recover a pending promotion without undoing an existing rollback."""

        active_method = getattr(self.registry, "active", None)
        if active_method is not None:
            active_hash = active_method()
        else:
            load_method = getattr(self.store, "load_deployment", None)
            active_hash = load_method().active_hash if load_method is not None else None
        if active_hash == candidate.hash:
            return False
        history_method = getattr(self.store, "list_promotions", None)
        if history_method is None:
            # Without durable promotion history, an existing PASS report is not
            # enough to distinguish a pending promotion from a later rollback.
            return False
        return not any(
            candidate.hash in (row.get("from_hash"), row.get("to_hash"))
            for row in history_method()
        )

    def _promote_if_pass(self, experiment_id: str, candidate: CandidateVersion, report: EvaluationReport) -> bool:
        if report.gate_status != "PASS":
            return False
        if (
            report.candidate_hash != candidate.hash
            or not report.evidence_id
            or not report.task_revision
            or not report.environment_revision
        ):
            return False
        self.registry.promote(  # type: ignore[attr-defined]
            candidate.hash, candidate.hash, expected_generation=self._expected_generation()
        )
        self._event(experiment_id, "promotion", {"candidate_hash": candidate.hash})
        return True

    def _dispatch(self, experiment_id: str, request: ExecutionRequest) -> ExecutionResult:
        """Dispatch once, retrying only when the adapter proves nothing started."""

        start_attempt = 1
        while True:
            try:
                return self.runner.run(request)
            except ExecutionNotStarted as exc:
                self._event(experiment_id, "execution_start_failed", {"error": str(exc)})
                if start_attempt == MAX_START_ATTEMPTS:
                    raise
                start_attempt += 1
                self._prepare()

    @staticmethod
    def _merge_execution_costs(results: list[ExecutionResult]) -> CostBreakdown:
        merged: dict[str, int | None | str] = {}
        for category in COST_CATEGORIES:
            values = [getattr(result.cost_breakdown, category) for result in results]
            if any(value is None for value in values):
                merged[category] = None
            elif all(value == NOT_APPLICABLE for value in values):
                merged[category] = NOT_APPLICABLE
            else:
                merged[category] = sum(
                    0 if value == NOT_APPLICABLE else value for value in values
                )
        return CostBreakdown(**merged)

    def _combine_task_results(
        self,
        results: list[ExecutionResult],
        request: ExecutionRequest,
    ) -> ExecutionResult:
        if not results:
            raise ValueError("at least one task result is required")
        if all(result.terminal_status == "SUCCEEDED" for result in results):
            status = "SUCCEEDED"
        elif any(result.terminal_status == "TIMED_OUT" for result in results):
            status = "TIMED_OUT"
        else:
            status = "FAILED"
        execution_state = (
            "COMPLETED"
            if all(result.execution_state == "COMPLETED" for result in results)
            else "UNCERTAIN"
        )
        billing_state = (
            "REPORTED"
            if all(
                result.billing_state == "REPORTED"
                and not result.cost_breakdown.has_unknown()
                for result in results
            )
            else "UNKNOWN"
        )
        return ExecutionResult(
            config_hash=request.config_hash,
            task_revision=request.task_revision,
            environment_revision=request.environment_revision,
            terminal_status=status,
            evidence_refs=tuple(
                ref for result in results for ref in result.evidence_refs
            ) or (request.idempotency_key,),
            cost_breakdown=self._merge_execution_costs(results),
            output=[result.output for result in results],
            idempotency_key=request.idempotency_key,
            reservation_id=request.reservation_id,
            execution_state=execution_state,
            billing_state=billing_state,
            verifier_revision=request.verifier_revision,
            config=dict(request.config) if request.config is not None else None,
        )

    @staticmethod
    def _tasks_for_config(
        config: Mapping[str, Any] | None,
        tasks: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        return select_tasks_for_config(config, tasks)

    def _mark_intent(self, idempotency_key: str, state: str) -> None:
        method = getattr(self.store, "mark_execution_intent", None)
        if callable(method):
            try:
                method(idempotency_key, state)
            except Exception:  # noqa: BLE001
                # Preserve the original execution/recovery error.
                return

    def _execute_tasks(
        self,
        experiment_id: str,
        request: ExecutionRequest,
        tasks: list[dict[str, Any]],
        baseline: CandidateVersion,
        candidate: CandidateVersion,
    ) -> ExecutionResult:
        tasks = self._tasks_for_config(request.config, tasks)
        results: list[ExecutionResult] = []
        for task in tasks:
            task_id = task.get("task_id")
            if not task_id:
                raise ValueError("every executable task requires task_id")
            subtask_request = replace(
                request,
                task=task,
                idempotency_key=f"{request.idempotency_key}:{task_id}",
            )
            result = ensure_resumable_dispatch(self.store, subtask_request.idempotency_key)
            try:
                if result is None:
                    result = self._dispatch(experiment_id, subtask_request)
                result = self._authoritative_result(
                    result,
                    baseline,
                    candidate,
                    task_revision=request.task_revision,
                    environment_revision=request.environment_revision,
                    idempotency_key=subtask_request.idempotency_key,
                    reservation_id=request.reservation_id,
                    verifier_revision=request.verifier_revision,
                )
                self._save_execution(experiment_id, result)
            except ExecutionNotStarted:
                self._mark_intent(subtask_request.idempotency_key, "START_FAILED")
                raise
            except Exception:
                self._mark_intent(subtask_request.idempotency_key, "UNCERTAIN")
                raise
            results.append(result)
        return self._combine_task_results(results, request)

    def _executable_baseline(
        self,
        spec: dict[str, Any],
        baseline: CandidateVersion,
        tasks: list[dict[str, Any]],
        task_revision: str,
        environment_revision: str,
        verifier_revision: str,
    ) -> ExecutionResult:
        experiment_id = spec["experiment_id"]
        key = f"baseline:{baseline.hash}:{task_revision}:{environment_revision}"
        persisted = self._get_execution(experiment_id, key)
        if persisted is not None:
            result = self._authoritative_result(
                persisted,
                baseline,
                baseline,
                task_revision=task_revision,
                environment_revision=environment_revision,
                idempotency_key=key,
                reservation_id=persisted.reservation_id,
                verifier_revision=verifier_revision,
            )
            snapshot = self.budget.snapshot(experiment_id)
            open_reservations = set(snapshot.get("open_reservations", ()))
            settled_reservations = set(snapshot.get("settled_reservations", ()))
            reservation_id = result.reservation_id
            if result.cost_micro_usd is not None and not result.requires_reconciliation:
                if reservation_id in open_reservations:
                    self.budget.settle(cast(str, reservation_id), result.cost_micro_usd)
                elif reservation_id not in settled_reservations:
                    raise ExecutionReconciliationRequired(key)
            elif reservation_id in open_reservations:
                self.budget.hold_unknown(cast(str, reservation_id))
            return result
        ensure_resumable_dispatch(self.store, key)
        amount = spec.get(
            "baseline_reservation_micro_usd", spec.get("reservation_micro_usd", 1_000_000)
        )
        reservation_id = self.store.reserve(experiment_id, amount)  # type: ignore[attr-defined]
        request = ExecutionRequest(
            config_hash=baseline.hash,
            task_revision=task_revision,
            environment_revision=environment_revision,
            idempotency_key=key,
            reservation_id=reservation_id,
            config=baseline.to_payload(),
            task=tasks[0],
            verifier_revision=verifier_revision,
        )
        self.store.save_execution_intent(  # type: ignore[attr-defined]
            experiment_id=experiment_id,
            trial_id=f"baseline-{baseline.hash[:12]}",
            reservation_id=reservation_id,
            request=request,
        )
        try:
            result = self._execute_tasks(experiment_id, request, tasks, baseline, baseline)
            result = self._authoritative_result(
                result,
                baseline,
                baseline,
                task_revision=task_revision,
                environment_revision=environment_revision,
                idempotency_key=key,
                reservation_id=reservation_id,
                verifier_revision=verifier_revision,
            )
            self._save_execution(experiment_id, result)
            if result.cost_micro_usd is not None and not result.requires_reconciliation:
                self.budget.settle(reservation_id, result.cost_micro_usd)
            else:
                self.budget.hold_unknown(reservation_id)
            return result
        except ExecutionNotStarted:
            prior_results = any(
                self._get_execution(
                    experiment_id, f"{key}:{task.get('task_id')}"
                )
                is not None
                for task in self._tasks_for_config(request.config, tasks)
            )
            if prior_results:
                # The overall baseline has already started.  Only a failure of
                # the first dispatch may release its reservation.
                self._mark_intent(key, "UNCERTAIN")
                try:
                    self.budget.hold_unknown(reservation_id)
                except Exception:  # noqa: S110, BLE001
                    pass
            else:
                self.store.release_reservation(reservation_id)  # type: ignore[attr-defined]
                self.store.mark_execution_intent(key, "START_FAILED")  # type: ignore[attr-defined]
            raise
        except Exception:
            self.store.mark_execution_intent(key, "UNCERTAIN")  # type: ignore[attr-defined]
            raise

    def _executable_tasks(self, spec: dict[str, Any]) -> list[dict[str, Any]]:
        raw_tasks = spec.get("tasks")
        if raw_tasks is None and isinstance(spec.get("task"), Mapping):
            raw_tasks = [spec["task"]]
        if not isinstance(raw_tasks, list) or not raw_tasks:
            raise ValueError("executable experiment requires a non-empty tasks list")
        tasks = [dict(task) for task in raw_tasks if isinstance(task, Mapping)]
        if len(tasks) != len(raw_tasks):
            raise ValueError("every task must be a mapping")
        return tasks

    def run_executable(self, experiment_id: str) -> RunResult:
        """Run the executable task -> verify -> evaluate -> promote path."""

        spec = self.store.get_experiment(experiment_id)
        if spec is None:
            raise KeyError(f"unknown experiment {experiment_id}")
        spec = dict(spec, experiment_id=experiment_id)
        # Resume reconciliation: close the ask/tell crash windows against the
        # durable TrialBinding/FeedbackIntent records before anything is reused
        # or promoted.  A held candidate never promotes automatically.
        outcome: ReconciliationOutcome | None = None
        if self.optimizer is not None and isinstance(self.optimizer, TrialReconciler):
            try:
                outcome = self.optimizer.reconcile(cast(TrialBindingStore, self.store), experiment_id)
            except Exception:  # noqa: BLE001
                outcome = None
                self._event(experiment_id, "reconciliation_failed", {})
            if outcome is not None:
                for number in outcome.orphan_upstream_numbers:
                    self._event(
                        experiment_id,
                        "upstream_trial_held",
                        {"upstream_number": number},
                    )
                for binding_id in outcome.sent:
                    self._event(experiment_id, "feedback_resent", {"binding_id": binding_id})
        baseline = self._candidate(spec, "baseline")
        candidate = self._candidate(spec, "candidate")
        tasks = self._executable_tasks(spec)
        task_revision = spec.get("task_revision", tasks[0].get("revision", "r1"))
        environment_revision = spec.get(
            "environment_revision", tasks[0].get("environment_digest", "unknown-environment")
        )
        verifier_revision = spec.get(
            "verifier_revision", spec.get("verifier_ref", "unknown-verifier")
        )
        attempt = spec.get("attempt", 1)
        key = f"{experiment_id}:{candidate.hash}:{task_revision}:{attempt}"
        existing_trials = [
            trial
            for trial in self.store.list_trials(experiment_id)
            if trial["attempt"] == attempt and trial["task_revision"] == task_revision
        ]
        proposal = None
        restarting = False
        if spec.get("optimizer_enabled", False):
            if existing_trials:
                # The reconciled best TOLD trial drives the confirmation when
                # the search identified one; otherwise the last local trial.
                preferred = outcome.best_candidate_hash if outcome is not None else None
                # debt3 allowlist: the lookup may miss (None) — guarded right below.
                candidate = self.registry.get(preferred) if preferred else None  # type: ignore[assignment]
                if candidate is None:
                    candidate = self.registry.get(existing_trials[-1]["candidate_hash"])  # type: ignore[attr-defined]
                if candidate is None:
                    raise ValueError("missing persisted executable candidate")
                key = f"{experiment_id}:{candidate.hash}:{task_revision}:{attempt}"
            else:
                if self.optimizer is None:
                    raise ValueError("optimizer_enabled requires an Optimizer port")
                proposal = self.optimizer.ask(baseline, spec.get("optimizer_context", {}))
                proposal.require_capabilities(self.runner.capabilities())
                candidate = compose_candidate(baseline, proposal)
                self.registry.register(candidate)  # type: ignore[attr-defined]
                key = f"{experiment_id}:{candidate.hash}:{task_revision}:{attempt}"
        try:
            baseline_result = self._executable_baseline(
                spec,
                baseline,
                tasks,
                task_revision,
                environment_revision,
                verifier_revision,
            )
        except ExecutionNotStarted:
            return RunResult(
                "INCONCLUSIVE", ("execution_not_started",), False, candidate.hash
            )
        except Exception:  # noqa: BLE001
            return RunResult(
                "INCONCLUSIVE",
                ("baseline_execution_uncertain", "unknown_cost"),
                False,
                candidate.hash,
            )
        if (
            not baseline_result.is_terminal()
            or baseline_result.terminal_status != "SUCCEEDED"
            or baseline_result.requires_reconciliation
        ):
            reason = (
                "baseline_execution_not_successful"
                if baseline_result.is_terminal()
                else "baseline_reconciliation_required"
            )
            return RunResult("INCONCLUSIVE", (reason,), False, candidate.hash)

        existing = self._trial_for_key(experiment_id, key)
        if existing is None and existing_trials:
            existing = existing_trials[-1]
        if existing is not None and existing["status"] == "START_FAILED":
            restarting = True
        if existing is not None and not restarting:
            if existing["status"] in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED"}:
                persisted = self._get_execution(experiment_id, key)
                if persisted is None:
                    return RunResult(
                        "INCONCLUSIVE", ("execution_evidence_missing",), True, candidate.hash
                    )
                try:
                    persisted = self._authoritative_result(
                        persisted,
                        baseline,
                        candidate,
                        task_revision=task_revision,
                        environment_revision=environment_revision,
                        idempotency_key=key,
                        reservation_id=existing.get("reservation_id") or persisted.reservation_id,
                        verifier_revision=verifier_revision,
                    )
                except ValueError:
                    return RunResult(
                        "INCONCLUSIVE", ("execution_identity_mismatch",), True, candidate.hash
                    )
                report = self._get_evaluation(experiment_id, candidate.hash)
                if report is None:
                    # Independent confirmation: re-evaluate the settled
                    # evidence under a fresh confirmation evaluation ID.
                    report = self.evaluator.evaluate(baseline_result, persisted, self._policy(spec))
                    self._save_evaluation(experiment_id, candidate.hash, report)
                held = outcome.held_candidate_hashes if outcome is not None else frozenset()
                promoted = False
                if (
                    candidate.hash not in held
                    and report.gate_status == "PASS"
                    and self._promotion_needs_recovery(candidate)
                ):
                    promoted = self._promote_if_pass(experiment_id, candidate, report)
                if outcome is not None:
                    record_confirmation = getattr(self.store, "record_confirmation_evaluation", None)
                    if callable(record_confirmation):
                        record_confirmation(
                            experiment_id=experiment_id,
                            candidate_hash=candidate.hash,
                            upstream_number=(
                                outcome.best_upstream_number
                                if outcome.best_candidate_hash == candidate.hash
                                else None
                            ),
                            gate_status=report.gate_status,
                            report_id=report.evidence_id,
                        )
                return self._result_from_report(report, True, candidate, promoted=promoted)
            if existing["status"] in {
                "RUNNING",
                "RESERVED",
                "EXECUTION_UNCERTAIN",
                "BILLING_UNCERTAIN",
            }:
                persisted = self._get_execution(experiment_id, key)
                if (
                    persisted is not None
                    and persisted.is_terminal()
                    and not persisted.requires_reconciliation
                ):
                    try:
                        reservation_reference = self._reservation_reference(existing, persisted)
                        snapshot = self.budget.snapshot(experiment_id)
                        if reservation_reference in snapshot.get("open_reservations", ()):
                            self.budget.settle(
                                cast(str, reservation_reference), persisted.cost_micro_usd
                            )
                        self.store.finalize_trial(  # type: ignore[attr-defined]
                            existing["trial_id"],
                            persisted.terminal_status,
                            persisted.cost_micro_usd,
                        )
                    except Exception:  # noqa: BLE001
                        return RunResult(
                            "INCONCLUSIVE",
                            ("budget_reconciliation_required",),
                            True,
                            candidate.hash,
                        )
                    return self.run_executable(experiment_id)
                return RunResult(
                    "INCONCLUSIVE",
                    ("execution_reconciliation_required",),
                    True,
                    candidate.hash,
                )

        if existing is not None and restarting:
            trial_id = existing["trial_id"]
            reservation_id = self.store.restart_trial(  # type: ignore[attr-defined]
                trial_id, spec.get("reservation_micro_usd", 1_000_000)
            )
        else:
            trial_id = f"{experiment_id}-{candidate.hash[:12]}-t{attempt}"
            reservation_id = None
        request = ExecutionRequest(
            config_hash=candidate.hash,
            task_revision=task_revision,
            environment_revision=environment_revision,
            idempotency_key=key,
            reservation_id=reservation_id,
            attempt=attempt,
            config=candidate.to_payload(),
            task=tasks[0],
            verifier_revision=verifier_revision,
        )
        if not restarting:
            reserve_trial = getattr(self.store, "reserve_trial", None)
            if not callable(reserve_trial):
                raise ValueError("executable experiments require atomic SQLite reservations")
            reservation_id = reserve_trial(
                experiment_id=experiment_id,
                amount_micro_usd=spec.get("reservation_micro_usd", 1_000_000),
                trial_id=trial_id,
                candidate_hash=candidate.hash,
                task_revision=task_revision,
                environment_revision=environment_revision,
                attempt=attempt,
                idempotency_key=key,
                status="RUNNING",
                request=request,
            )
            request = replace(request, reservation_id=reservation_id)
        if proposal is not None and isinstance(self.optimizer, TrialReconciler):
            # Link the complete configuration to the upstream trial before
            # execution so a crash leaves a matchable durable record.
            self.optimizer.attach_trial_binding(
                experiment_id=experiment_id,
                request_id=key,
                trial_id=trial_id,
                candidate_hash=candidate.hash,
                proposal=proposal,
            )
        if proposal is not None and (
            proposal.cost_breakdown is None or proposal.cost_breakdown.has_unknown()
        ):
            return self._uncertain(
                spec,
                candidate.hash,
                trial_id,
                reservation_id,
                None,
                "BILLING_UNCERTAIN",
                ("unknown_cost",),
            )
        try:
            result = self._execute_tasks(experiment_id, request, tasks, baseline, candidate)
            result = self._authoritative_result(
                result,
                baseline,
                candidate,
                task_revision=task_revision,
                environment_revision=environment_revision,
                idempotency_key=key,
                reservation_id=reservation_id,
                verifier_revision=verifier_revision,
            )
            self._save_execution(experiment_id, result)
        except ExecutionNotStarted:
            prior_results = any(
                self._get_execution(
                    experiment_id, f"{key}:{task.get('task_id')}"
                )
                is not None
                for task in self._tasks_for_config(request.config, tasks)
            )
            if prior_results:
                # A later task failing to start does not make the whole
                # candidate restartable: earlier task calls may be billed.
                self._mark_intent(key, "UNCERTAIN")
                return self._uncertain(
                    spec,
                    candidate.hash,
                    trial_id,
                    reservation_id,
                    None,
                    "EXECUTION_UNCERTAIN",
                    ("execution_uncertain", "unknown_cost"),
                )
            self.store.record_start_failure(trial_id)  # type: ignore[attr-defined]
            return RunResult(
                "INCONCLUSIVE", ("execution_not_started",), restarting, candidate.hash
            )
        except ValueError as exc:
            reason = (
                "verifier_revision_mismatch"
                if "verifier_revision" in str(exc)
                else "execution_identity_mismatch"
            )
            return self._uncertain(
                spec,
                candidate.hash,
                trial_id,
                reservation_id,
                None,
                "EXECUTION_UNCERTAIN",
                (reason, "unknown_cost"),
            )
        except Exception:  # noqa: BLE001
            return self._uncertain(
                spec,
                candidate.hash,
                trial_id,
                reservation_id,
                None,
                "EXECUTION_UNCERTAIN",
                ("execution_uncertain", "unknown_cost"),
            )
        if not result.is_terminal() or result.requires_reconciliation:
            return self._uncertain(
                spec,
                candidate.hash,
                trial_id,
                reservation_id,
                result,
                "EXECUTION_UNCERTAIN",
                ("execution_uncertain", "unknown_cost"),
            )
        try:
            self.budget.settle(reservation_id, result.cost_micro_usd)
        except Exception:  # noqa: BLE001
            return self._uncertain(
                spec,
                candidate.hash,
                trial_id,
                reservation_id,
                result,
                "BILLING_UNCERTAIN",
                ("budget_settlement_failed", "unknown_cost"),
            )
        self.store.finalize_trial(trial_id, result.terminal_status, result.cost_micro_usd)  # type: ignore[attr-defined]
        report = self.evaluator.evaluate(baseline_result, result, self._policy(spec))
        self._save_evaluation(experiment_id, candidate.hash, report)
        self._event(experiment_id, "trial_finished", {"trial_id": trial_id, "gate": report.gate_status})
        if proposal is not None and self.optimizer is not None:
            try:
                self.optimizer.tell(proposal, report)
            except Exception:  # noqa: BLE001
                self._event(
                    experiment_id,
                    "optimizer_feedback_failed",
                    {"proposal": proposal.optimizer_source},
                )
        promoted = self._promote_if_pass(experiment_id, candidate, report)
        return RunResult(
            report.gate_status,
            report.reasons,
            restarting,
            candidate.hash,
            promoted=promoted,
            report=report,
        )

    def run(self, experiment_id: str) -> RunResult:
        spec = self.store.get_experiment(experiment_id)
        if spec is None:
            raise KeyError(f"unknown experiment {experiment_id}")
        spec = dict(spec, experiment_id=experiment_id)
        baseline = self._candidate(spec, "baseline")
        candidate = self._candidate(spec, "candidate")
        task_revision = spec.get("task_revision", "r1")
        attempt = spec.get("attempt", 1)
        existing_trials = [
            trial
            for trial in self.store.list_trials(experiment_id)
            if trial["attempt"] == attempt and trial["task_revision"] == task_revision
        ]
        restarting = bool(existing_trials) and existing_trials[-1]["status"] == "START_FAILED"
        if restarting or not existing_trials:
            try:
                self._prepare()
            except ExecutionNotStarted as exc:
                return self._not_started(experiment_id, candidate, exc, restarting)
        proposal = None
        existing = None
        if spec.get("optimizer_enabled", False):
            if existing_trials:
                # The trial is the durable record of the proposal already made.
                # Do not ask the optimizer again while resuming this attempt.
                persisted_hash = existing_trials[-1]["candidate_hash"]
                # debt3 allowlist: the lookup may miss (None) — guarded right below.
                candidate = self.registry.get(persisted_hash)  # type: ignore[assignment]
                if candidate is None:
                    raise ValueError(f"missing persisted candidate {persisted_hash}")
                existing = existing_trials[-1]
            else:
                if self.optimizer is None:
                    raise ValueError("optimizer_enabled requires an Optimizer port")
                proposal = self.optimizer.ask(baseline, spec.get("optimizer_context", {}))
                proposal.require_capabilities(self.runner.capabilities())
                candidate = compose_candidate(baseline, proposal)
                self.registry.register(candidate)  # type: ignore[attr-defined]

        key = f"{experiment_id}:{candidate.hash}:{task_revision}:{attempt}"
        if existing is None:
            existing = self._trial_for_key(experiment_id, key)
        if existing is not None:
            if existing["status"] in {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED"}:
                report = self._get_evaluation(experiment_id, candidate.hash)
                environment_revision = spec.get("environment_revision", "fake-env")
                if report is not None and report.gate_status == "PASS" and (
                    report.candidate_hash != candidate.hash
                    or report.baseline_hash != baseline.hash
                    or report.task_revision != task_revision
                    or report.environment_revision != environment_revision
                    or report.evidence_id != key
                ):
                    # A persisted report is not a substitute for the current
                    # request identity.  Hold it instead of promoting stale
                    # evidence after a restart.
                    report = EvaluationReport(
                        gate_status="INCONCLUSIVE",
                        reasons=("stale_evaluation_identity",),
                        candidate_hash=candidate.hash,
                        baseline_hash=baseline.hash,
                        task_revision=task_revision,
                        environment_revision=environment_revision,
                        evidence_id=key,
                    )
                recovered_evaluation = False
                if report is None:
                    persisted = self._get_execution(experiment_id, key)
                    if persisted is not None:
                        try:
                            reservation_reference = self._reservation_reference(existing, persisted)
                            persisted = self._authoritative_result(
                                persisted,
                                baseline,
                                candidate,
                                task_revision=task_revision,
                                environment_revision=spec.get("environment_revision", "fake-env"),
                                idempotency_key=key,
                                reservation_id=reservation_reference,
                            )
                        except ValueError:
                            report = EvaluationReport(
                                gate_status="INCONCLUSIVE",
                                reasons=("execution_identity_mismatch",),
                            )
                        else:
                            if reservation_reference is None:
                                report = EvaluationReport(
                                    gate_status="INCONCLUSIVE",
                                    reasons=("budget_reconciliation_required",),
                                )
                            else:
                                report = self.evaluator.evaluate(
                                    self._baseline_result(spec, baseline), persisted, self._policy(spec)
                                )
                                self._save_evaluation(experiment_id, candidate.hash, report)
                                recovered_evaluation = True
                    else:
                        report = EvaluationReport(
                            gate_status="INCONCLUSIVE",
                            reasons=("execution_evidence_missing",),
                        )
                promoted = False
                if report.gate_status == "PASS" and (
                    recovered_evaluation or self._promotion_needs_recovery(candidate)
                ):
                    promoted = self._promote_if_pass(experiment_id, candidate, report)
                return self._result_from_report(report, True, candidate, promoted=promoted)
            if existing["status"] in {"RUNNING", "RESERVED", "EXECUTION_UNCERTAIN", "BILLING_UNCERTAIN"}:
                persisted = self._get_execution(experiment_id, key)
                if persisted is not None:
                    try:
                        reservation_reference = self._reservation_reference(existing, persisted)
                        persisted = self._authoritative_result(
                            persisted,
                            baseline,
                            candidate,
                            task_revision=task_revision,
                            environment_revision=spec.get("environment_revision", "fake-env"),
                            idempotency_key=key,
                            reservation_id=reservation_reference,
                        )
                    except ValueError:
                        return RunResult(
                            "INCONCLUSIVE",
                            ("execution_identity_mismatch",),
                            True,
                            candidate.hash,
                        )
                if (
                    persisted is not None
                    and persisted.config_hash == candidate.hash
                    and persisted.is_terminal()
                    and not persisted.requires_reconciliation
                    and persisted.cost_micro_usd is not None
                ):
                    snapshot = self.budget.snapshot(experiment_id)
                    open_ids = list(snapshot.get("open_reservations", ()))
                    settled_ids = set(snapshot.get("settled_reservations", ()))
                    try:
                        target_reservation = self._reservation_reference(existing, persisted)
                    except ValueError:
                        return RunResult(
                            "INCONCLUSIVE",
                            ("execution_identity_mismatch",),
                            True,
                            candidate.hash,
                        )
                    # Never infer a reservation from the open-reservation list.
                    # A missing reference requires operator reconciliation.
                    can_recover = target_reservation is not None and (
                        target_reservation in open_ids or target_reservation in settled_ids
                    )
                    if can_recover:
                        try:
                            if target_reservation in open_ids:
                                self.budget.settle(
                                    cast(str, target_reservation), persisted.cost_micro_usd
                                )
                            self.store.finalize_trial(
                                existing["trial_id"], persisted.terminal_status, persisted.cost_micro_usd
                            )
                        except Exception:  # noqa: BLE001
                            return RunResult(
                                "INCONCLUSIVE",
                                ("budget_reconciliation_required",),
                                True,
                                candidate.hash,
                            )
                        return self.run(experiment_id)
                    return RunResult(
                        "INCONCLUSIVE",
                        ("budget_reconciliation_required",),
                        True,
                        candidate.hash,
                    )
                report = self._get_evaluation(experiment_id, candidate.hash)
                if report is None:
                    report = EvaluationReport(
                        gate_status="INCONCLUSIVE",
                        reasons=("execution_reconciliation_required",),
                    )
                return self._result_from_report(report, True, candidate)

        reservation_amount = spec.get("reservation_micro_usd", 1_000_000)
        environment_revision = spec.get("environment_revision", "fake-env")
        trial_id = f"{experiment_id}-{candidate.hash[:12]}-t{attempt}"
        reserve_trial = getattr(self.store, "reserve_trial", None)
        if restarting:
            # debt3: restarting implies a START_FAILED trial was persisted for
            # this key, so `existing` is the resumed trial (runtime invariant).
            trial_id = cast(dict[str, Any], existing)["trial_id"]
            reservation_id = self.store.restart_trial(trial_id, reservation_amount)  # type: ignore[attr-defined]
        elif callable(reserve_trial):
            reservation_id = reserve_trial(
                experiment_id=experiment_id,
                amount_micro_usd=reservation_amount,
                trial_id=trial_id,
                candidate_hash=candidate.hash,
                task_revision=task_revision,
                environment_revision=environment_revision,
                attempt=attempt,
                idempotency_key=key,
                status="RUNNING",
            )
        else:
            # Compatibility for non-SQLite store implementations.  They do
            # not gain an atomic guarantee or a durable reservation reference.
            reservation_id = self.budget.reserve(experiment_id, reservation_amount)
            self.store.insert_trial(
                trial_id, experiment_id, candidate.hash, task_revision, attempt, key, "RUNNING", reservation_amount
            )
        if proposal is not None and (
            proposal.cost_breakdown is None or proposal.cost_breakdown.has_unknown()
        ):
            # Do not dispatch a billed request when the optimizer has not
            # declared complete required-cost coverage.  The reservation is
            # retained as unknown spending for later reconciliation.
            return self._uncertain(
                spec,
                candidate.hash,
                trial_id,
                reservation_id,
                None,
                "BILLING_UNCERTAIN",
                ("unknown_cost",),
            )
        request = ExecutionRequest(
            config_hash=candidate.hash,
            task_revision=task_revision,
            environment_revision=environment_revision,
            idempotency_key=key,
            reservation_id=reservation_id,
            attempt=attempt,
        )
        try:
            result = self._dispatch(experiment_id, request)
        except ExecutionNotStarted:
            record_start_failure = getattr(self.store, "record_start_failure", None)
            if not callable(record_start_failure):
                return self._uncertain(
                    spec, candidate.hash, trial_id, reservation_id, None, "EXECUTION_UNCERTAIN",
                    ("execution_not_started", "budget_reconciliation_required"),
                )
            record_start_failure(trial_id)
            return RunResult("INCONCLUSIVE", ("execution_not_started",), restarting, candidate.hash)
        except Exception:  # noqa: BLE001
            return self._uncertain(
                spec, candidate.hash, trial_id, reservation_id, None, "EXECUTION_UNCERTAIN",
                ("execution_uncertain", "unknown_cost"),
            )
        # The request is authoritative for identity and reservation.  Conflicting
        # adapter identity is held rather than silently rewritten.
        try:
            result = self._authoritative_result(
                result,
                baseline,
                candidate,
                task_revision=task_revision,
                environment_revision=spec.get("environment_revision", "fake-env"),
                idempotency_key=key,
                reservation_id=reservation_id,
            )
        except ValueError:
            return self._uncertain(
                spec,
                candidate.hash,
                trial_id,
                reservation_id,
                None,
                "EXECUTION_UNCERTAIN",
                ("execution_identity_mismatch", "unknown_cost"),
            )

        if not spec.get("cost_known", True):
            unknown_result = replace(
                result,
                cost_breakdown=CostBreakdown(target_agent=None),
                billing_state="UNKNOWN",
            )
            return self._uncertain(
                spec, candidate.hash, trial_id, reservation_id, unknown_result, "BILLING_UNCERTAIN", ("unknown_cost",)
            )

        if not result.is_terminal() or result.requires_reconciliation:
            if result.cost_micro_usd is not None and result.billing_state == "REPORTED":
                try:
                    self.budget.settle(reservation_id, result.cost_micro_usd)
                except Exception:  # noqa: S110, BLE001
                    pass
            return self._uncertain(
                spec, candidate.hash, trial_id, reservation_id, result, "EXECUTION_UNCERTAIN",
                ("execution_uncertain", "unknown_cost"),
            )

        # Persist the external outcome before billing or terminal transitions so
        # a crash can be reconciled without repeating the external call.
        self._save_execution(experiment_id, result)
        try:
            self.budget.settle(reservation_id, result.cost_micro_usd)
        except Exception:  # noqa: BLE001
            return self._uncertain(
                spec, candidate.hash, trial_id, reservation_id, result, "BILLING_UNCERTAIN",
                ("budget_settlement_failed", "unknown_cost"),
            )
        self.store.finalize_trial(trial_id, result.terminal_status, result.cost_micro_usd)

        baseline_result = self._baseline_result(spec, baseline)
        report = self.evaluator.evaluate(baseline_result, result, self._policy(spec))
        self._save_evaluation(experiment_id, candidate.hash, report)
        self._event(experiment_id, "trial_finished", {"trial_id": trial_id, "gate": report.gate_status})
        if proposal is not None and self.optimizer is not None:
            try:
                self.optimizer.tell(proposal, report)
            except Exception:  # noqa: BLE001
                self._event(experiment_id, "optimizer_feedback_failed", {"proposal": proposal.optimizer_source})

        promoted = self._promote_if_pass(experiment_id, candidate, report)
        return RunResult(
            report.gate_status,
            report.reasons,
            restarting,
            candidate.hash,
            promoted=promoted,
            report=report,
        )

    def rollback(self, expected_generation: int | None = None) -> str | None:
        deployment = self.registry.rollback(expected_generation)  # type: ignore[attr-defined]
        self._event("deployment", "rollback", {"active_hash": deployment.active_hash})
        return deployment.active_hash
