"""Strands Evals optimizer adapters: client contract + real-SDK bridge.

Two boundaries live here:

1. ``StrandsEvalsOptimizer`` — the common client-injected contract shared by
   the remaining optimizers (unchanged; see test_remaining_optimizers).
2. The real-SDK bridge: a translation layer from the Strands Evals
   ``Optimizer``/``Experiment`` output (``Candidate``/``CandidateView``/
   ``Patch``/``OptimizationResult``) into the platform's standard
   ``CandidateProposal`` and complete ``CandidateVersion`` configuration,
   plus ``StrandsStudySession`` — the F01/F02 resume/reconcile driver that
   binds an experiment to the SDK run directory.

The SDK is imported lazily inside this module only; the domain and contracts
stay SDK-free.  Paths that would require a model/LLM are never called here:
the bridge validates the conversion contract at the offline evaluator/scorer
boundary, and live connectivity stays behind its approval gate (G1/G5/G7).
The SDK carries usage counts, never prices: unpriced usage stays unknown
cost and is held (DDD), never converted to free.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from optimizer_platform.contracts.candidate import (
    ALLOWED_SEARCH_FIELDS,
    PROTECTED_FIELDS,
    CandidateProposal,
    CandidateVersion,
    ProposalRejected,
    canonical_hash,
    import_candidate_config,
)
from optimizer_platform.contracts.capabilities import CAP_RESUME, AdapterCapabilities
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.execution import CostBreakdown
from optimizer_platform.contracts.reconciliation import (
    ReconciliationOutcome,
    TrialBinding,
    TrialBindingStore,
)
from optimizer_platform.contracts.study import (
    StudyBindingStore,
    StudyMissingError,
)
from optimizer_platform.integrations.optimizers.client import ClientOptimizer
from optimizer_platform.modules.optimization.domain import (
    best_told_candidate,
    compose_candidate,
    reconcile_study_binding,
    search_spec_digest,
)

# SDK run directories are named ``<name>-<date>-<time>-<hex>``; the study name
# doubles as the run-directory prefix so a bound run is found, never guessed.
_NAME_RE = re.compile(r"[a-z0-9_-]+")
_SOURCE = "strands_evals"
_OPTIMIZER_ID = "strands_evals"

if TYPE_CHECKING:

    class _SessionBindingStore(StudyBindingStore, TrialBindingStore):
        """The durable store satisfies both ports; SqliteStore implements both."""


class StrandsEvalsOptimizer(ClientOptimizer):
    source = "strands_evals"


def strands_sdk_version() -> str:
    """Return the installed distribution version without importing the SDK."""

    try:
        from importlib.metadata import PackageNotFoundError
        from importlib.metadata import version as dist_version

        return dist_version("strands-agents-evals")
    except PackageNotFoundError as exc:  # pragma: no cover - depends on extra
        raise RuntimeError(
            "strands-agents-evals is not installed; install the pinned "
            "'strands-agents-evals[optimization]' extra"
        ) from exc


# --------------------------------------------------------------------------
# Bridge translation: real-SDK output -> standard proposal / full config.
# Pure functions over duck-typed SDK objects; no SDK import happens here.
# --------------------------------------------------------------------------


def proposal_from_strands_candidate(
    view: Any,
    parent: CandidateVersion,
    *,
    source: str = _SOURCE,
    cost_breakdown: CostBreakdown | None = None,
) -> CandidateProposal:
    """Translate one SDK candidate view (``CandidateView``/``Candidate``) exactly.

    Rejects — never silently repairs or fabricates:
    non-mapping ``values``/``changed``, changed keys missing from ``values``,
    entries without ``"new"``, protected or non-searchable surfaces
    (``ProposalRejected``), and non-JSON/non-finite values (via
    ``CandidateProposal``).  The parent's untouched keys are kept whole by
    :func:`full_config_from_strands`, so the proposal carries only the diff.
    """

    values = getattr(view, "values", None)
    changed = getattr(view, "changed", None)
    if not isinstance(values, Mapping) or not isinstance(changed, Mapping):
        raise ValueError("strands candidate must expose mapping values and changed")  # noqa: TRY004
    protected: set[str] = set()
    outside: set[str] = set()
    changed_fields: list[str] = []
    config_diff: dict[str, Any] = {}
    for key, sides in changed.items():
        if not isinstance(key, str) or not isinstance(sides, Mapping):
            raise ValueError(  # noqa: TRY004
                "strands changed entries must be str -> mapping with 'new'"
            )
        if key in PROTECTED_FIELDS:
            protected.add(key)
        elif key not in ALLOWED_SEARCH_FIELDS:
            outside.add(key)
        if key not in values:
            raise ValueError(
                f"strands changed key {key!r} is missing from candidate values"
            )
        if "new" not in sides:
            raise ValueError(f"strands changed entry for {key!r} lacks 'new'")
        changed_fields.append(key)
        config_diff[key] = sides["new"]
    if protected:
        raise ProposalRejected(
            f"strands candidate touches protected fields: {sorted(protected)}"
        )
    if outside:
        raise ProposalRejected(
            f"strands candidate touches non-searchable fields: {sorted(outside)}"
        )
    return CandidateProposal(
        optimizer_source=source,
        parent_hash=parent.hash,
        changed_fields=tuple(changed_fields),
        config_diff=config_diff,
        required_capabilities=frozenset(),
        cost_breakdown=cost_breakdown,
    )


def full_config_from_strands(
    parent: CandidateVersion, proposal: CandidateProposal
) -> CandidateVersion:
    """Compose the complete candidate config and prove lossless re-import (A04)."""

    version = compose_candidate(parent, proposal)
    reimported = import_candidate_config(
        version.to_payload(), expected_hash=version.hash
    )
    if reimported.hash != version.hash:  # defensive; import_candidate_config checks
        raise ValueError("strands full config re-import mismatch")
    return version


def decide_strands_feedback(*, intent_state: str, upstream_committed: bool) -> str:
    """Decide the terminal-notification action against the SDK run directory.

    Strands has no external trial-notification API: the committed state is the
    saved result (the candidate's trials recorded in ``result.json``).  A
    committed candidate reuses its TOLD record; anything else (uncommitted,
    killed iteration, contradiction) is held for reconciliation.  A send is
    never fabricated.
    """

    if intent_state == "RECONCILE":
        return "RECONCILE"
    if upstream_committed:
        return "TOLD"
    return "RECONCILE"


def _marker_spec(marker: Any) -> dict[str, Any]:
    options = getattr(marker, "options", None)
    return {
        "kind": type(marker).__name__,
        "default": getattr(marker, "default", None),
        "min_value": getattr(marker, "min_value", None),
        "max_value": getattr(marker, "max_value", None),
        "options": list(options) if options is not None else None,
    }


def _role_spec(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return tuple(getattr(item, "name", str(item)) for item in value)


# Declarative ``build_task`` port for the runtime factory (debt1): a config
# template renders from the candidate values and the case, so the CLI direct
# path can express the F08 offline task without importing the SDK here.
_TEMPLATE_TOKEN_RE = re.compile(r"\{([A-Za-z0-9_.]+)\}")
_CASE_FIELDS = frozenset({"name", "input", "expected_output"})


def build_task_from_template(
    template: str, space_keys: Iterable[str]
) -> Callable[[Any], Callable[[Any], str]]:
    """Build the SDK ``build_task`` port from a declarative config template.

    ``{space_key}`` renders from ``ctx.values``; ``{case.name}``,
    ``{case.input}`` and ``{case.expected_output}`` render from the case.
    Unknown placeholders are rejected at build time, never guessed.  The
    closure is SDK-free: the SDK only ever sees the returned callable.
    """

    if not isinstance(template, str) or not template:
        raise ValueError("task_template must be a non-empty string")
    keys = frozenset(space_keys)
    for token in {match.group(1) for match in _TEMPLATE_TOKEN_RE.finditer(template)}:
        if token in keys:
            continue
        surface, _, field = token.partition(".")
        if surface == "case" and field in _CASE_FIELDS:
            continue
        raise ValueError(
            f"task_template placeholder {token!r} is not a space key or case field"
        )

    def build_task(ctx: Any) -> Callable[[Any], str]:
        values = ctx.values

        def task(case: Any) -> str:
            parts: list[str] = []
            position = 0
            for match in _TEMPLATE_TOKEN_RE.finditer(template):
                parts.append(template[position : match.start()])
                token = match.group(1)
                if token in keys:
                    parts.append(str(values[token]))
                else:
                    parts.append(str(getattr(case, token.partition(".")[2])))
                position = match.end()
            parts.append(template[position:])
            return "".join(parts)

        return task

    return build_task


class StrandsStudySession:
    """Drive one Strands Evals run per experiment over the F01/F02 bindings.

    Implements the ``Optimizer`` ask/tell port plus the separate ``StudyResumer``
    and ``TrialReconciler`` capabilities.  ``experiment``/``space``/``build_task``
    are injected ports (SDK objects are passed through opaquely; the SDK module
    itself is imported lazily or injected for offline tests), so the domain and
    this module never require the SDK at import time.

    Resume reopens the bound run directory through the ``StudyBinding`` (a
    changed spec raises ``SearchSpecMismatchError``; a deleted run raises
    ``StudyMissingError``; neither recreates).  ``ask`` reuses the saved
    champion when the run directory exists, so resuming alone adds no rollouts
    and no charges (R08).  ``tell``/``reconcile`` treat the saved result as the
    upstream state; uncommitted intents are held (RECONCILE), never resent.
    """

    def __init__(
        self,
        *,
        experiment: Any,
        space: Mapping[str, Any],
        build_task: Any,
        base_dir: str | Path,
        seed: int = 0,
        split: Any = None,
        budget: Any = None,
        proposals_per_iteration: int = 2,
        cost_breakdown: CostBreakdown | None = None,
        sdk_module: Any = None,
        sdk_version: str | None = None,
    ) -> None:
        if not callable(build_task):
            raise TypeError("build_task must be callable")
        if not isinstance(space, Mapping) or not space:
            raise ValueError("space must be a non-empty mapping")
        for key in space:
            if not isinstance(key, str) or not key:
                raise ValueError("space keys must be non-empty strings")
        self._experiment = experiment
        self._space = dict(space)
        self._build_task = build_task
        self._base_dir = Path(base_dir)
        self._seed = seed
        self._split = split
        self._budget = budget
        self._proposals_per_iteration = proposals_per_iteration
        self._cost_breakdown = (
            cost_breakdown if cost_breakdown is not None else CostBreakdown()
        )
        self._injected_sdk = sdk_module
        self._injected_version = sdk_version
        self._binding_store: _SessionBindingStore | None = None
        self._experiment_id: str | None = None
        self._run_dir: Path | None = None
        self._last_result: Any = None
        # (upstream number, proposal, durable binding id or None)
        self._pending: list[tuple[int, CandidateProposal, str | None]] = []

    # -- port surface -------------------------------------------------------

    def name(self) -> str:
        return _SOURCE

    def capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities(frozenset({CAP_RESUME}))

    def last_result(self) -> Any:
        """The saved/returned OptimizationResult of the current process, if any."""

        return self._last_result

    def run_dir(self) -> Path | None:
        """The bound SDK run directory discovered by resume_study, if any."""

        return self._run_dir

    def search_digest(self) -> str:
        """Semantic digest of the search spec (space/split/budget/seed/cases)."""

        return search_spec_digest(
            {
                "space": {
                    key: _marker_spec(marker) for key, marker in self._space.items()
                },
                "split": self._split_spec(),
                "budget": self._budget_spec(),
                "seed": self._seed,
                "proposals_per_iteration": self._proposals_per_iteration,
                "cases": self._cases_spec(),
            }
        )

    def _split_spec(self) -> Any:
        if self._split is None:
            return None
        return {
            role: _role_spec(getattr(self._split, role, None))
            for role in ("train", "validation", "test")
        }

    def _budget_spec(self) -> Any:
        if self._budget is None:
            return None
        return {
            "max_rollouts": getattr(self._budget, "max_rollouts", None),
            "max_iterations": getattr(self._budget, "max_iterations", None),
        }

    def _cases_spec(self) -> Any:
        cases = getattr(self._experiment, "cases", None)
        if cases is None:
            return None
        return tuple(getattr(case, "name", str(case)) for case in cases)

    # -- SDK boundary (lazy; injectable for offline tests) -------------------

    def _sdk_module(self) -> Any:
        if self._injected_sdk is not None:
            return self._injected_sdk
        try:
            import strands_evals.optimization as module  # type: ignore[import-not-found]
        except ImportError as exc:  # pragma: no cover - depends on extra
            raise RuntimeError(
                "strands_evals.optimization is not installed; install the pinned "
                "'strands-agents-evals[optimization]' extra"
            ) from exc
        return module

    def _sdk_version(self) -> str:
        if self._injected_version is not None:
            return self._injected_version
        return strands_sdk_version()

    # -- F01 study resume ----------------------------------------------------

    def resume_study(
        self, binding_store: StudyBindingStore, experiment_id: str
    ) -> None:
        """Bind or reopen the durable run directory of this experiment.

        The stored spec decides ownership, never the run-directory name alone.
        A mismatch raises ``SearchSpecMismatchError``; a bound run that vanished
        (trial bindings exist) raises ``StudyMissingError``; neither falls back
        to creating a replacement run.  Two run directories under one study
        name are ambiguous and refuse to guess.
        """

        study_name = f"harness-{experiment_id}"
        storage_ref = str(self._base_dir)
        digest = self.search_digest()
        binding = binding_store.get_study_binding(experiment_id, _OPTIMIZER_ID)
        if binding is not None:
            reconcile_study_binding(
                binding,
                study_name=study_name,
                storage_ref=storage_ref,
                search_digest=digest,
            )
            self._binding_store = binding_store  # type: ignore[assignment]
            self._experiment_id = experiment_id
            self._run_dir = self._discover_run_dir(study_name)
            if self._run_dir is None and self._has_trial_bindings(
                binding_store, experiment_id
            ):
                raise StudyMissingError(
                    f"bound strands run for study {study_name!r} is missing from "
                    f"{storage_ref!r}; refusing to recreate the search history"
                )
            return
        binding = binding_store.bind_study(
            experiment_id,
            _OPTIMIZER_ID,
            storage_ref=storage_ref,
            study_name=study_name,
            search_digest=digest,
            sdk_version=self._sdk_version(),
        )
        reconcile_study_binding(
            binding,
            study_name=study_name,
            storage_ref=storage_ref,
            search_digest=digest,
        )
        self._binding_store = binding_store  # type: ignore[assignment]
        self._experiment_id = experiment_id
        self._run_dir = self._discover_run_dir(study_name)

    def _discover_run_dir(self, study_name: str) -> Path | None:
        base = self._base_dir
        if not base.exists():
            return None
        matches = sorted(path for path in base.glob(f"{study_name}-*") if path.is_dir())
        if not matches:
            return None
        if len(matches) > 1:
            raise RuntimeError(
                f"ambiguous strands run directories for study {study_name!r}: "
                f"{[str(path) for path in matches]}"
            )
        return matches[0]

    @staticmethod
    def _has_trial_bindings(store: Any, experiment_id: str) -> bool:
        listing = getattr(store, "list_trial_bindings", None)
        if not callable(listing):
            return False
        return bool(listing(experiment_id))

    # -- Optimizer port ------------------------------------------------------

    def ask(
        self, parent: CandidateVersion, context: dict[str, Any]
    ) -> CandidateProposal:
        if not isinstance(context, dict):
            raise TypeError("context must be a dict")
        protected = PROTECTED_FIELDS & set(context)
        if protected:
            raise ValueError(
                f"optimizer context contains protected fields: {sorted(protected)}"
            )
        if self._binding_store is None or self._experiment_id is None:
            raise RuntimeError(
                "durable strands study is not bound; call resume_study before ask"
            )
        experiment_id = self._experiment_id
        if not _NAME_RE.fullmatch(experiment_id):
            raise ValueError(
                "experiment_id must use SDK-safe name characters [a-z0-9_-]"
            )
        study_name = f"harness-{experiment_id}"
        sdk = self._sdk_module()
        if self._run_dir is None:
            if self._has_trial_bindings(self._binding_store, experiment_id):
                raise StudyMissingError(
                    f"bound strands run for study {study_name!r} is missing; "
                    "refusing to recreate the search history"
                )
            optimizer = sdk.Optimizer(
                self._experiment,
                build_task=self._build_task,
                space=self._space,
                split=self._split,
                budget=self._budget,
                base_dir=self._base_dir,
                name=study_name,
                seed=self._seed,
                proposals_per_iteration=self._proposals_per_iteration,
            )
        else:
            optimizer = sdk.Optimizer.resume(
                self._run_dir,
                experiment=self._experiment,
                build_task=self._build_task,
                space=self._space,
                budget=self._budget,
            )
        result = optimizer.run()
        self._run_dir = Path(result.run_dir)
        self._last_result = result
        view = self._champion_view(result)
        proposal = proposal_from_strands_candidate(
            view, parent, source=_SOURCE, cost_breakdown=self._cost_breakdown
        )
        binding_id = self._record_ask_binding(view.number, proposal)
        self._pending.append((view.number, proposal, binding_id))
        return proposal

    def _champion_view(self, result: Any) -> Any:
        validation = getattr(result, "validation", None)
        champion_id = getattr(validation, "champion_id", None)
        candidates = getattr(result, "candidates", None)
        if not isinstance(candidates, Mapping) or not champion_id:
            raise ValueError(
                "strands result must expose validation.champion_id and candidates mapping"
            )
        try:
            return candidates[champion_id]
        except KeyError:
            raise ValueError(
                f"strands champion {champion_id!r} is missing from candidates"
            ) from None

    def _record_ask_binding(
        self, upstream_number: int, proposal: CandidateProposal
    ) -> str | None:
        """Persist the ASK_PENDING correspondence; idempotent per upstream number."""

        store = self._binding_store
        if store is None or self._experiment_id is None:
            return None
        record = getattr(store, "record_trial_binding", None)
        if not callable(record):
            return None
        for binding in store.list_trial_bindings(self._experiment_id):
            if binding.upstream_number == upstream_number:
                return binding.binding_id
        binding = record(
            experiment_id=self._experiment_id,
            upstream_number=upstream_number,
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

    def tell(self, proposal: CandidateProposal, report: EvaluationReport) -> None:
        """Save the terminal-notification intent, then record TOLD or hold.

        The intent (TELL_PENDING) is durable before the committed-state check,
        so a crash in the window is closed by ``reconcile``: a committed
        upstream candidate becomes TOLD, an uncommitted or contradictory one is
        held (RECONCILE) without resend or promotion.  A valueless failure
        (None) stays strictly apart from the numeric 0.0.
        """

        pending = next(
            (item for item in reversed(self._pending) if item[1] == proposal),
            None,
        )
        if pending is None:
            raise ValueError("strands proposal is not pending")
        number, _, binding_id = pending
        quality = report.quality
        if (
            report.gate_status == "INCONCLUSIVE"
            or quality is None
            or not math.isfinite(quality)
        ):
            notify_value = None
        else:
            notify_value = float(quality)
        store = self._binding_store
        if store is None or binding_id is None:
            return  # ephemeral: nothing durable to notify
        intent = store.record_feedback_intent(
            binding_id=binding_id,
            upstream_number=number,
            report_id=report.evidence_id,
            outcome=report.gate_status,
            value=notify_value,
            payload_digest=canonical_hash(
                {
                    "outcome": report.gate_status,
                    "value": notify_value,
                    "report_id": report.evidence_id,
                }
            ),
            state="TELL_PENDING",
        )
        binding = self._find_binding(binding_id)
        if binding is not None and binding.state != "TELL_PENDING":
            store.update_trial_binding(
                binding_id, expected_revision=binding.revision, state="TELL_PENDING"
            )
        action = decide_strands_feedback(
            intent_state="TELL_PENDING",
            upstream_committed=self._upstream_committed(number),
        )
        binding = self._find_binding(binding_id)
        if action == "TOLD":
            store.set_feedback_intent_state(
                intent.intent_id, "TOLD", expected_revision=intent.revision
            )
            if binding is not None and binding.state != "TOLD":
                store.update_trial_binding(
                    binding_id, expected_revision=binding.revision, state="TOLD"
                )
        else:
            store.set_feedback_intent_state(
                intent.intent_id, "RECONCILE", expected_revision=intent.revision
            )
            if binding is not None and binding.state != "RECONCILE":
                store.update_trial_binding(
                    binding_id, expected_revision=binding.revision, state="RECONCILE"
                )
        self._pending.remove((number, proposal, binding_id))

    def _find_binding(self, binding_id: str | None) -> TrialBinding | None:
        store = self._binding_store
        if store is None or self._experiment_id is None or binding_id is None:
            return None
        for binding in store.list_trial_bindings(self._experiment_id):
            if binding.binding_id == binding_id:
                return binding
        return None

    def _upstream_committed(self, upstream_number: int) -> bool:
        result = (
            self._last_result
            if self._last_result is not None
            else self._load_saved_result()
        )
        if result is None:
            return False
        candidates = getattr(result, "candidates", None)
        if not isinstance(candidates, Mapping):
            return False
        return any(
            getattr(view, "number", None) == upstream_number
            for view in candidates.values()
        )

    def _load_saved_result(self) -> Any:
        if self._run_dir is None:
            return None
        path = Path(self._run_dir) / "result.json"
        if not path.exists():
            return None
        # A corrupt saved result propagates (A05): never silently PASS.
        return self._sdk_module().OptimizationResult.from_file(path)

    # -- F02 reconciliation ---------------------------------------------------

    def reconcile(
        self, binding_store: TrialBindingStore, experiment_id: str
    ) -> ReconciliationOutcome:
        """Close the ask/tell crash windows against the saved run directory."""

        self._binding_store = binding_store  # type: ignore[assignment]
        self._experiment_id = experiment_id
        if self._run_dir is None:
            self._run_dir = self._discover_run_dir(f"harness-{experiment_id}")
        result = self._load_saved_result()
        candidates: Mapping[Any, Any] = (
            getattr(result, "candidates", {}) if result is not None else {}
        )
        if not isinstance(candidates, Mapping):
            candidates = {}
        committed_numbers = {
            view.number
            for view in candidates.values()
            if getattr(view, "number", None) is not None
        }
        bindings = binding_store.list_trial_bindings(experiment_id)
        bound_numbers = {
            binding.upstream_number
            for binding in bindings
            if binding.upstream_number is not None
        }
        told: list[str] = []
        held: list[str] = []
        held_hashes: set[str] = set()
        entries: list[tuple[float, int, str]] = []
        for binding in bindings:
            intent = binding_store.get_feedback_intent(binding.binding_id)
            if intent is None:
                # No planned notification: the runner's trial path owns reuse;
                # reconciliation never fabricates one.
                continue
            action = decide_strands_feedback(
                intent_state=intent.state,
                upstream_committed=binding.upstream_number in committed_numbers,
            )
            if action == "TOLD":
                if intent.state != "TOLD":
                    binding_store.set_feedback_intent_state(
                        intent.intent_id, "TOLD", expected_revision=intent.revision
                    )
                if binding.state != "TOLD":
                    binding_store.update_trial_binding(
                        binding.binding_id,
                        expected_revision=binding.revision,
                        state="TOLD",
                    )
                told.append(binding.binding_id)
                if (
                    intent.value is not None
                    and binding.candidate_hash is not None
                    and binding.upstream_number is not None
                ):
                    entries.append(
                        (intent.value, binding.upstream_number, binding.candidate_hash)
                    )
            else:
                if intent.state != "RECONCILE":
                    binding_store.set_feedback_intent_state(
                        intent.intent_id, "RECONCILE", expected_revision=intent.revision
                    )
                if binding.state != "RECONCILE":
                    binding_store.update_trial_binding(
                        binding.binding_id,
                        expected_revision=binding.revision,
                        state="RECONCILE",
                    )
                held.append(binding.binding_id)
                if binding.candidate_hash is not None:
                    held_hashes.add(binding.candidate_hash)
        best = best_told_candidate(entries)
        orphan_numbers = sorted(
            number for number in committed_numbers if number not in bound_numbers
        )
        return ReconciliationOutcome(
            told=tuple(told),
            sent=(),  # Strands has no external trial-notification API to resend to
            held=tuple(held),
            held_candidate_hashes=frozenset(held_hashes),
            orphan_upstream_numbers=tuple(orphan_numbers),
            best_candidate_hash=best[2] if best is not None else None,
            best_upstream_number=best[1] if best is not None else None,
            best_value=best[0] if best is not None else None,
        )
