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
from typing import Any, cast

from optimizer_platform.contracts.candidate import (
    CandidateProposal,
    CandidateVersion,
    canonical_hash,
)
from optimizer_platform.contracts.capabilities import (
    CAP_CONFIG_EXPORT,
    AdapterCapabilities,
)
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.execution import CostBreakdown
from optimizer_platform.contracts.reconciliation import (
    ReconciliationOutcome,
    TrialBinding,
    TrialBindingStore,
    UpstreamTrial,
)
from optimizer_platform.contracts.study import StudyBindingStore, StudyMissingError
from optimizer_platform.modules.optimization.domain import (
    FEEDBACK_SEND,
    FEEDBACK_TOLD,
    best_told_candidate,
    decide_feedback_action,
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
    if type(exc).__name__ in ("IntegrityError", "OperationalError"):
        # The storage bootstrap can lose either constraint or DDL races
        # (e.g. "table alembic_version already exists"), both surfaced as
        # wrapped errors whose DBAPI original is a sqlite3 error.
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
        # (upstream trial, proposal, durable binding id or None); the binding
        # id is only known on the durable path (resume_study wired a store).
        self._pending: list[tuple[Any, CandidateProposal, str | None]] = []
        self._last_parent: CandidateVersion | None = None
        self._last_proposal: CandidateProposal | None = None
        self._storage = storage
        self._binding_store: TrialBindingStore | None = None
        self._experiment_id: str | None = None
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
        processes converge on the winning binding instead of forking.  The
        process that committed the binding keeps owning study creation
        across retries; a binding committed elsewhere still never recreates.
        """

        if self._study is not None or self._storage is None:
            return
        # Durable path: remember the correspondence store so ask/tell can
        # persist TrialBinding/FeedbackIntent records before and after the
        # notification, and reconcile can re-read them after a crash.
        # debt3: the runtime store object implements both binding protocols;
        # the cast is a runtime no-op (attribute type reflects ask/tell use).
        self._binding_store = cast(TrialBindingStore, binding_store)
        self._experiment_id = experiment_id
        optuna = self._load_optuna()
        study_name = f"harness-{experiment_id}"
        digest = self._search_digest()
        last: BaseException | None = None
        # Mutable creator flag: bind_study commits *before* create_study, so
        # ownership must survive an exception raised by the creation race.
        owned = {"committed": False}
        for attempt in range(_RESUME_ATTEMPTS):
            try:
                self._bind_or_open_study(
                    optuna, binding_store, experiment_id, study_name, digest, owned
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
        owned: dict,
    ) -> None:
        """Bind or reopen the study; ``owned`` tracks the creator role."""

        # debt3: resume_study() only reaches this after checking storage is
        # set; the cast is a runtime no-op.
        storage = cast(str, self._storage)
        binding = binding_store.get_study_binding(experiment_id, "optuna")
        if binding is not None:
            reconcile_study_binding(
                binding,
                study_name=study_name,
                storage_ref=storage,
                search_digest=digest,
            )
            try:
                self._study = optuna.load_study(
                    study_name=binding.study_name, storage=binding.storage_ref
                )
            except KeyError:
                if not owned["committed"]:
                    # Another session committed this binding long ago; a
                    # missing study is deletion, never a creation licence.
                    raise
                # This process committed the binding but its create_study
                # lost the bootstrap race: keep owning creation until the
                # study exists instead of deadlocking on load_study.
                self._study = optuna.create_study(
                    study_name=binding.study_name,
                    storage=binding.storage_ref,
                    direction="maximize",
                    load_if_exists=True,
                )
            return
        binding = binding_store.bind_study(
            experiment_id,
            "optuna",
            storage_ref=storage,
            study_name=study_name,
            search_digest=digest,
            sdk_version=str(optuna.__version__),
        )
        owned["committed"] = True
        # A concurrent initializer may have won with a different spec.
        reconcile_study_binding(
            binding,
            study_name=study_name,
            storage_ref=storage,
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
        binding_id = self._record_ask_binding(trial, proposal)
        self._pending.append((trial, proposal, binding_id))
        self._last_parent = parent
        self._last_proposal = proposal
        return proposal

    def _record_ask_binding(self, trial: Any, proposal: CandidateProposal) -> str | None:
        """Persist the ASK_PENDING correspondence before the runner executes.

        The upstream number is unique once assigned; the local identity
        (request/trial/candidate) is linked later by ``attach_trial_binding``.
        An ephemeral or injected study has no binding store and records none.
        """

        store = self._binding_store
        if store is None or self._experiment_id is None:
            return None
        record = getattr(store, "record_trial_binding", None)
        if not callable(record):
            return None
        binding = record(
            experiment_id=self._experiment_id,
            upstream_number=trial.number,
            proposal_hash=canonical_hash(proposal.to_payload()),
            state="ASK_PENDING",
        )
        return binding.binding_id

    def attach_trial_binding(
        self,
        *,
        experiment_id: str,
        request_id: str,
        trial_id: str,
        candidate_hash: str,
        proposal: CandidateProposal,
    ) -> TrialBinding | None:
        """Link the complete configuration to the upstream trial before running."""

        if self._binding_store is None or experiment_id != self._experiment_id:
            return None
        entry = next(
            (item for item in reversed(self._pending) if item[1] == proposal),
            None,
        )
        if entry is None or entry[2] is None:
            return None
        binding_id = entry[2]
        for binding in self._binding_store.list_trial_bindings(experiment_id):
            if binding.binding_id != binding_id:
                continue
            return self._binding_store.update_trial_binding(
                binding_id,
                expected_revision=binding.revision,
                request_id=request_id,
                trial_id=trial_id,
                candidate_hash=candidate_hash,
                state="PROPOSED",
            )
        return None

    def _failure_state(self):
        try:
            from optuna.trial import TrialState
        except ImportError:
            return "FAIL"
        return TrialState.FAIL

    def tell(self, proposal: CandidateProposal, report: EvaluationReport) -> None:
        """Save the notification intent, notify upstream, then record TOLD.

        The intent (TELL_PENDING) is durable before the SDK call, so a crash
        in the window is closed by ``reconcile``: a matching committed
        upstream trial becomes TOLD, a clearly undelivered one is sent by the
        owner exactly once, and a contradiction is held (RECONCILE) without
        resend or promotion.  A valueless failure (None) stays apart from the
        numeric 0.0 in the persisted intent.
        """

        pending = next(
            (item for item in reversed(self._pending) if item[1] == proposal),
            None,
        )
        if pending is None:
            raise ValueError("Optuna proposal is not pending")
        trial, _, binding_id = pending
        # debt3: a pending proposal implies the study was loaded by ask();
        # the cast is a runtime no-op (study is an untyped optuna object).
        study = cast(Any, self._study)
        quality = report.quality
        valueless = (
            report.gate_status == "INCONCLUSIVE"
            or quality is None
            or not math.isfinite(quality)
        )
        notify_value = None if valueless else float(cast(float, quality))
        intent = self._record_tell_intent(trial, binding_id, report, notify_value)
        if valueless:
            study.tell(trial, state=self._failure_state())
        else:
            study.tell(trial, notify_value)
        self._pending.remove((trial, proposal, binding_id))
        if intent is not None:
            self._mark_told(trial.number, binding_id, intent)

    def _record_tell_intent(
        self,
        trial: Any,
        binding_id: str | None,
        report: EvaluationReport,
        notify_value: float | None,
    ):
        store = self._binding_store
        if store is None or binding_id is None or self._experiment_id is None:
            return None
        record = getattr(store, "record_feedback_intent", None)
        if not callable(record):
            return None
        digest_source = {
            "outcome": report.gate_status,
            "value": notify_value,
            "report_id": report.evidence_id,
        }
        intent = record(
            binding_id=binding_id,
            upstream_number=trial.number,
            report_id=report.evidence_id,
            outcome=report.gate_status,
            value=notify_value,
            payload_digest=canonical_hash(digest_source),
            state="TELL_PENDING",
        )
        binding = self._find_binding(binding_id)
        if binding is not None and binding.state != "TELL_PENDING":
            update = getattr(store, "update_trial_binding", None)
            if callable(update):
                update(
                    binding_id,
                    expected_revision=binding.revision,
                    state="TELL_PENDING",
                )
        return intent

    def _mark_told(self, upstream_number: int, binding_id: str | None, intent) -> None:
        store = self._binding_store
        if store is None or binding_id is None:
            return
        set_state = getattr(store, "set_feedback_intent_state", None)
        if callable(set_state):
            set_state(intent.intent_id, "TOLD", expected_revision=intent.revision)
        binding = self._find_binding(binding_id)
        update = getattr(store, "update_trial_binding", None)
        if binding is not None and binding.state != "TOLD" and callable(update):
            update(binding_id, expected_revision=binding.revision, state="TOLD")

    def _find_binding(self, binding_id: str):
        store = self._binding_store
        if store is None or self._experiment_id is None:
            return None
        for binding in store.list_trial_bindings(self._experiment_id):
            if binding.binding_id == binding_id:
                return binding
        return None

    @staticmethod
    def _upstream_trial(frozen_trial: Any) -> UpstreamTrial:
        state = getattr(frozen_trial.state, "name", None)
        if state is None:
            state = str(frozen_trial.state)
        if state not in {"RUNNING", "COMPLETE", "FAIL"}:
            state = "UNKNOWN"
        value = getattr(frozen_trial, "value", None)
        return UpstreamTrial(
            number=int(frozen_trial.number), state=state, value=value
        )

    def reconcile(
        self, binding_store: TrialBindingStore, experiment_id: str
    ) -> ReconciliationOutcome:
        """Close the ask/tell crash windows against the durable records.

        Reads the persisted TrialBinding/FeedbackIntent rows and the upstream
        trial states once, then per binding: a matching committed trial is
        TOLD (no resend), a clearly undelivered pending intent is sent by the
        owner exactly once, and a contradiction, an unmatched upstream number,
        or an unknown state is held (RECONCILE) — never resent, re-executed,
        or promoted.  Upstream trials without a binding are reported as
        orphans so the caller can hold them.
        """

        told: list[str] = []
        sent: list[str] = []
        held: list[str] = []
        held_hashes: set[str] = set()
        if self._study is None:
            return ReconciliationOutcome()
        upstream = {
            trial.number: self._upstream_trial(trial)
            for trial in self._study.get_trials(deepcopy=False)
        }
        bindings = binding_store.list_trial_bindings(experiment_id)
        bound_numbers = {
            binding.upstream_number
            for binding in bindings
            if binding.upstream_number is not None
        }
        best_entries: list[tuple[float, int, str]] = []
        for binding in bindings:
            outcome_state = self._reconcile_binding(
                binding_store, binding, upstream, told, sent, held, held_hashes
            )
            if outcome_state == "TOLD" and binding.candidate_hash is not None:
                intent = binding_store.get_feedback_intent(binding.binding_id)
                if intent is not None and intent.value is not None:
                    best_entries.append(
                        (intent.value, binding.upstream_number or 0, binding.candidate_hash)
                    )
        best = best_told_candidate(best_entries)
        return ReconciliationOutcome(
            told=tuple(told),
            sent=tuple(sent),
            held=tuple(held),
            held_candidate_hashes=frozenset(held_hashes),
            orphan_upstream_numbers=tuple(
                sorted(number for number in upstream if number not in bound_numbers)
            ),
            best_candidate_hash=best[2] if best is not None else None,
            best_upstream_number=best[1] if best is not None else None,
            best_value=best[0] if best is not None else None,
        )

    def _reconcile_binding(
        self,
        binding_store: TrialBindingStore,
        binding: TrialBinding,
        upstream: dict[int, UpstreamTrial],
        told: list[str],
        sent: list[str],
        held: list[str],
        held_hashes: set[str],
    ) -> str:
        """Reconcile one binding; returns the final binding state."""

        intent = binding_store.get_feedback_intent(binding.binding_id)
        observed = (
            upstream.get(binding.upstream_number)
            if binding.upstream_number is not None
            else None
        )
        if intent is None:
            if binding.state in {"ASK_PENDING", "PROPOSED"}:
                if observed is None or observed.state in {"COMPLETE", "FAIL"}:
                    # Unmatched upstream number, or a terminal upstream trial
                    # that was never notified: hold instead of guessing.
                    self._hold_binding(binding_store, binding, held, held_hashes)
                    return "RECONCILE"
                # Still running with nothing committed: the execution path
                # owns this trial; reconciliation leaves it waiting.
                return binding.state
            return binding.state
        action = decide_feedback_action(
            intent_state=intent.state,
            intent_value=intent.value,
            upstream_state=observed.state if observed is not None else "UNKNOWN",
            upstream_value=observed.value if observed is not None else None,
        )
        if action == FEEDBACK_TOLD:
            if intent.state != "TOLD":
                binding_store.set_feedback_intent_state(
                    intent.intent_id, "TOLD", expected_revision=intent.revision
                )
            self._transition_binding(binding_store, binding, "TOLD")
            told.append(binding.binding_id)
            return "TOLD"
        if action == FEEDBACK_SEND:
            self._send_pending_feedback(intent)
            binding_store.set_feedback_intent_state(
                intent.intent_id, "TOLD", expected_revision=intent.revision
            )
            self._transition_binding(binding_store, binding, "TOLD")
            sent.append(binding.binding_id)
            return "TOLD"
        binding_store.set_feedback_intent_state(
            intent.intent_id, "RECONCILE", expected_revision=intent.revision
        )
        self._hold_binding(binding_store, binding, held, held_hashes)
        return "RECONCILE"

    def _send_pending_feedback(self, intent) -> None:
        # The upstream is clearly undelivered (RUNNING, nothing committed):
        # the owner notifies exactly once, by upstream trial number.
        study = cast(Any, self._study)
        if intent.value is None:
            study.tell(intent.upstream_number, state=self._failure_state())
        else:
            study.tell(intent.upstream_number, intent.value)

    def _transition_binding(self, binding_store: TrialBindingStore, binding: TrialBinding, state: str) -> None:
        update = getattr(binding_store, "update_trial_binding", None)
        if callable(update) and binding.state != state:
            update(binding.binding_id, expected_revision=binding.revision, state=state)

    def _hold_binding(
        self,
        binding_store: TrialBindingStore,
        binding: TrialBinding,
        held: list[str],
        held_hashes: set[str],
    ) -> None:
        self._transition_binding(binding_store, binding, "RECONCILE")
        held.append(binding.binding_id)
        if binding.candidate_hash is not None:
            held_hashes.add(binding.candidate_hash)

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
