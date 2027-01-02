"""F08 — Strands Evals real SDK: candidate generation -> execution -> resume.

Evidence categories are labeled per test (FOLLOWUP_TDD F08 counterexample rule:
live evidence and offline evidence must stay separated):

- ``offline``:   system python, fake SDK-shaped objects; no strands import;
- ``real-SDK``:  the dedicated pinned venv
  ``/mnt/e/huggingface/tmp/opencode/strands-venv`` (strands-agents-evals==1.14.0,
  deterministic offline task + evaluators, zero model calls).  These tests use
  ``pytest.importorskip("strands_evals")`` — the existing convention for
  SDK-missing environments (the system suite records them as declared skips,
  never as PASS); the strands-venv job runs this module with exit 0;
- ``live``:      G1 (real API calls), G5 (model download) and G7 (network scan)
  are not authorized -> NOT_RUN, listed in f08-report.md.

skip != PASS.  The v1 ledger (catalog/acceptance_ledger.yaml) is NOT rewritten;
the v2 view (F03) is derived from it.  The per-product C-condition mapping for
the offline side lives in var/runs/acceptance-followup-20261228/f08-report.md.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from optimizer_platform.bootstrap.experiment_runner import ExperimentRunner
from optimizer_platform.contracts.candidate import (
    ALLOWED_SEARCH_FIELDS,
    CandidateVersion,
    ProposalRejected,
    canonical_hash,
    import_candidate_config,
)
from optimizer_platform.contracts.capabilities import (
    CAP_CANCEL,
    CAP_RESUME,
    UnsupportedCapability,
)
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.execution import NOT_APPLICABLE, CostBreakdown
from optimizer_platform.contracts.study import (
    SearchSpecMismatchError,
    StudyMissingError,
)
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore
from optimizer_platform.integrations.evaluators.independent import IndependentVerifier
from optimizer_platform.integrations.optimizers.strands_evals import (
    StrandsEvalsOptimizer,
    StrandsStudySession,
    full_config_from_strands,
    proposal_from_strands_candidate,
)
from optimizer_platform.integrations.sandboxes.local import LocalSandboxRunner

_EVIDENCE: list[dict] = []

# Operator-declared cost for the full-flow job (the SDK usage carries no price;
# DDD keeps unpriced usage unknown — this test injects a known breakdown).
_COST_KNOWN = CostBreakdown(
    target_agent=250_000,
    candidate_generation=NOT_APPLICABLE,
    reflection=NOT_APPLICABLE,
    judge=NOT_APPLICABLE,
    retries=NOT_APPLICABLE,
    local_compute=NOT_APPLICABLE,
)


# --------------------------------------------------------------------------
# Fake SDK surface (offline category): duck-typed to the real Strands Evals
# Optimizer/Experiment/Candidate/CandidateView/OptimizationResult contract.
# --------------------------------------------------------------------------


class _FakeMarker:
    def __init__(self, default=None, options=None, min_value=None, max_value=None):
        self.default = default
        self.options = options
        self.min_value = min_value
        self.max_value = max_value


class _FakeCase:
    def __init__(self, name: str):
        self.name = name


class _FakeExperiment:
    def __init__(self, names):
        self.cases = [_FakeCase(name) for name in names]


class _FakeUsage:
    def __init__(self, model_calls: int = 0):
        self.model_calls = model_calls
        self.seconds = 0.0
        self.tokens = 0


class _FakeCost:
    def __init__(self, model_calls: int = 0):
        self.total = _FakeUsage(model_calls)
        self.agent: dict = {}
        self.judges: dict = {}
        self.proposers: dict = {}
        self.benchmark: dict = {}


class _FakeView:
    """CandidateView-shaped: values/changed mappings + number/id/origin."""

    def __init__(
        self,
        id,
        number,
        values,
        changed,
        parent_id=None,
        origin=("baseline",),
        rationale="",
    ):
        self.id = id
        self.number = number
        self.values = dict(values)
        self.changed = {key: dict(sides) for key, sides in changed.items()}
        self.parent_id = parent_id
        self.origin = list(origin)
        self.rationale = rationale


class _FakeValidation:
    def __init__(self, champion_id: str):
        self.champion_id = champion_id


class _FakeRunResult:
    """OptimizationResult-shaped with JSON round-trip through result.json."""

    def __init__(
        self, run_dir, baseline_id, champion_id, views, rollouts_spent, model_calls=0
    ):
        self.run_dir = Path(run_dir)
        self.baseline_id = baseline_id
        self.validation = _FakeValidation(champion_id)
        self.candidates = {view.id: view for view in views}
        self.rollouts_spent = rollouts_spent
        self.cost = _FakeCost(model_calls)
        self.stop_reason = "iterations"

    def to_file(self, path):
        payload = {
            "run_dir": str(self.run_dir),
            "baseline_id": self.baseline_id,
            "champion_id": self.validation.champion_id,
            "rollouts_spent": self.rollouts_spent,
            "model_calls": self.cost.total.model_calls,
            "candidates": {
                cid: {"number": v.number, "values": v.values, "changed": v.changed}
                for cid, v in self.candidates.items()
            },
        }
        Path(path).write_text(json.dumps(payload))
        return Path(path)

    @classmethod
    def from_file(cls, path):
        payload = json.loads(Path(path).read_text())
        views = [
            _FakeView(cid, data["number"], data["values"], data["changed"])
            for cid, data in payload["candidates"].items()
        ]
        return cls(
            Path(payload["run_dir"]),
            payload["baseline_id"],
            payload["champion_id"],
            views,
            payload["rollouts_spent"],
            payload["model_calls"],
        )


class _FakeStrandsOptimizer:
    """Optimizer-shaped: __init__(experiment, ..., name=, base_dir=) + resume(run_dir)."""

    runs_created = 0
    resumes = 0

    def __init__(
        self,
        experiment,
        factory=None,
        *,
        build_task=None,
        space=None,
        split=None,
        budget=None,
        base_dir=None,
        name=None,
        seed=0,
        proposals_per_iteration=2,
        **kwargs,
    ):
        self._base_dir = Path(base_dir)
        self._name = name
        self._run_dir = None

    @classmethod
    def resume(cls, run_dir, **kwargs):
        cls.resumes += 1
        instance = cls.__new__(cls)
        instance._run_dir = Path(run_dir)
        instance._base_dir = Path(run_dir).parent
        instance._name = None
        return instance

    def run(self):
        if self._run_dir is not None:
            # Reuse the saved result as is: no new run, no new rollouts.
            return _FakeRunResult.from_file(self._run_dir / "result.json")
        _FakeStrandsOptimizer.runs_created += 1
        self._run_dir = (
            self._base_dir
            / f"{self._name}-{_FakeStrandsOptimizer.runs_created:06d}-fake"
        )
        self._run_dir.mkdir(parents=True)
        baseline = _FakeView("base-id", 0, {"model_ref": "base"}, {})
        champ = _FakeView(
            "cand-id",
            1,
            {"model_ref": "candidate"},
            {"model_ref": {"old": "base", "new": "candidate"}},
            parent_id="base-id",
            origin=("numbers",),
        )
        result = _FakeRunResult(
            self._run_dir, "base-id", "cand-id", [baseline, champ], rollouts_spent=7
        )
        result.to_file(self._run_dir / "result.json")
        return result


def _fake_sdk_module():
    return SimpleNamespace(
        Optimizer=_FakeStrandsOptimizer, OptimizationResult=_FakeRunResult
    )


def _reset_fake_counters():
    _FakeStrandsOptimizer.runs_created = 0
    _FakeStrandsOptimizer.resumes = 0


def _fake_space():
    return {"model_ref": _FakeMarker(default="base", options=["base", "candidate"])}


def _session(
    base_dir,
    *,
    space=None,
    sdk_module=None,
    cost_breakdown=None,
    experiment=None,
    sdk_version="fake-0.0",
    **kwargs,
):
    return StrandsStudySession(
        experiment=experiment
        if experiment is not None
        else _FakeExperiment(["case-0", "case-1", "case-2", "case-3"]),
        space=space if space is not None else _fake_space(),
        build_task=lambda ctx: lambda case: "deterministic-output",
        base_dir=base_dir,
        seed=7,
        sdk_module=sdk_module,
        sdk_version=sdk_version,
        cost_breakdown=cost_breakdown,
        **kwargs,
    )


def _parent():
    return CandidateVersion(
        config={"model_ref": "base", "context_policy": {"max_chars": 2}}
    )


# --------------------------------------------------------------------------
# Platform harness pieces (offline runner jobs), F02-template shaped.
# --------------------------------------------------------------------------


class _ScriptedRunner(LocalSandboxRunner):
    def __init__(self, *args, crash_on_call=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.calls = 0
        self.crash_on_call = crash_on_call

    def run(self, request):
        self.calls += 1
        if self.crash_on_call is not None and self.calls == self.crash_on_call:
            raise KeyboardInterrupt
        result = super().run(request)
        target = (
            600_000 if request.config.get("model_ref") == "base" else 500_000
        ) // 2
        return replace(
            result,
            cost_breakdown=CostBreakdown(
                target_agent=target,
                candidate_generation=NOT_APPLICABLE,
                reflection=NOT_APPLICABLE,
                judge=NOT_APPLICABLE,
                retries=NOT_APPLICABLE,
                local_compute=NOT_APPLICABLE,
            ),
        )


class _CountingBudget:
    def __init__(self, inner: SqliteStore):
        self._inner = inner
        self.settle_calls = 0
        self.hold_calls = 0

    def reserve(self, experiment_id, amount_micro_usd):
        return self._inner.reserve(experiment_id, amount_micro_usd)

    def settle(self, reservation_id, actual_micro_usd, experiment_id=None):
        self.settle_calls += 1
        return self._inner.settle(reservation_id, actual_micro_usd, experiment_id)

    def hold_unknown(self, reservation_id, reason="unknown_billing"):
        self.hold_calls += 1
        return self._inner.hold_unknown(reservation_id, reason)

    def snapshot(self, experiment_id):
        return self._inner.snapshot(experiment_id)


class _CountingEvaluator:
    def __init__(self, inner):
        self._inner = inner
        self.calls = 0

    def evaluate(self, baseline, candidate, policy):
        self.calls += 1
        return self._inner.evaluate(baseline, candidate, policy)


def _task_command():
    # base scores 0.1; candidate scores 0.9/0.8 -> paired gate vs floor 0.5.
    return (
        sys.executable,
        "-c",
        (
            "from pathlib import Path; model=Path('model_ref.txt').read_text().strip(); "
            "text=Path('input.txt').read_text(); "
            "score=0.1 if model == 'base' else (0.9 if text == '10' else 0.8); "
            "Path('score.txt').write_text(str(score))"
        ),
    )


def _make_experiment_store(tmp_path: Path, *, experiment_id: str = "e8") -> SqliteStore:
    store = SqliteStore(tmp_path / "platform.sqlite")
    command = _task_command()
    tasks = [
        {
            "task_id": f"t{index}",
            "revision": "r1",
            "split": "validation",
            "input": str(index),
            "command": command,
            "verifier_ref": "score",
            "environment_digest": "env-1",
        }
        for index in (10, 11)
    ]
    store.create_experiment(
        experiment_id=experiment_id,
        baseline={"model_ref": "base", "context_policy": {"max_chars": 2}},
        candidate={"model_ref": "candidate", "context_policy": {"max_chars": 2}},
        budget_limit=10_000_000,
        quality_floor=0.5,
        tolerance=0.0,
        min_samples=2,
        baseline_quality=1.0,
        candidate_quality=1.0,
        details={
            "execution_mode": "executable",
            "tasks": tasks,
            "task_revision": "r1",
            "environment_revision": "env-1",
            "verifier_revision": "verifier-1",
            "optimizer_enabled": True,
            "optimizer_source": "strands_evals",
            "reservation_micro_usd": 1_000_000,
            "baseline_reservation_micro_usd": 1_000_000,
            "cost_known": True,
        },
    )
    return store


def _make_app(tmp_path: Path, store: SqliteStore, session: StrandsStudySession):
    workspace_root = tmp_path / "workspaces"
    command = _task_command()
    verifier_command = (
        sys.executable,
        "-c",
        (
            "import json; from pathlib import Path; score=float(Path('score.txt').read_text()); "
            "print(json.dumps({'score': score, 'success': True}))"
        ),
    )
    verifier = IndependentVerifier(
        verifiers={"score": verifier_command},
        task_registry={
            (f"t{index}", "r1"): {
                "verifier_ref": "score",
                "split": "validation",
                "environment_digest": "env-1",
                "verifier_revision": "verifier-1",
            }
            for index in (10, 11)
        },
        workspace_root=workspace_root,
        timeout_seconds=5,
    )
    budget = _CountingBudget(store)
    runner = _ScriptedRunner(
        workspace_root,
        allowed_commands={command},
        local_compute_rate_micro_usd_per_second=1000,
    )
    app = ExperimentRunner(
        store=store,
        runner=runner,
        evaluator=_CountingEvaluator(verifier),
        optimizer=session,
        budget=budget,
        registry=store,
        events=store,
    )
    return app, runner, budget


def _reconciliation_probe(store: SqliteStore, experiment_id: str) -> dict:
    bindings = store.list_trial_bindings(experiment_id)
    return {
        "told": [b.binding_id for b in bindings if b.state == "TOLD"],
        "states": {b.binding_id: b.state for b in bindings},
    }


@pytest.fixture()
def evidence(request):
    box: dict = {}
    yield box
    _EVIDENCE.append({"test": request.node.name, **box})


@pytest.fixture(scope="session", autouse=True)
def _dump_evidence():
    yield
    path = os.environ.get("F08_EVIDENCE_PATH")
    if path:
        Path(path).write_text(json.dumps(_EVIDENCE, indent=2, default=str))


@pytest.fixture(autouse=True)
def _reset_counters():
    _reset_fake_counters()
    yield
    _reset_fake_counters()


# --------------------------------------------------------------------------
# offline: bridge translation of SDK-shaped output into the full config.
# --------------------------------------------------------------------------


def test_bridge_converts_fake_sdk_candidate_to_full_config(evidence):
    view = _FakeView(
        "cand-id",
        1,
        {"model_ref": "candidate"},
        {"model_ref": {"old": "base", "new": "candidate"}},
        parent_id="base-id",
        origin=("numbers",),
        rationale="probe",
    )
    parent = _parent()
    proposal = proposal_from_strands_candidate(view, parent, cost_breakdown=_COST_KNOWN)

    assert proposal.optimizer_source == "strands_evals"
    assert proposal.parent_hash == parent.hash
    assert proposal.changed_fields == ("model_ref",)
    assert proposal.to_payload() == {"model_ref": "candidate"}
    assert proposal.cost_breakdown == _COST_KNOWN
    assert set(proposal.changed_fields) <= ALLOWED_SEARCH_FIELDS

    version = full_config_from_strands(parent, proposal)
    reimported = import_candidate_config(
        version.to_payload(), expected_hash=version.hash
    )
    assert reimported.hash == version.hash  # A04: export -> re-import hash match
    assert version.config["model_ref"] == "candidate"
    assert version.config["context_policy"] == {"max_chars": 2}  # parent kept whole
    evidence.update(
        proposal_hash=canonical_hash(proposal.to_payload()),
        candidate_hash=version.hash,
        input_digest=canonical_hash({"parent": parent.to_payload()}),
    )


def test_bridge_rejects_protected_and_non_searchable_surfaces(evidence):
    parent = _parent()
    protected_view = _FakeView(
        "x", 1, {"quality_floor": 0.9}, {"quality_floor": {"old": 0.5, "new": 0.9}}
    )
    with pytest.raises(ProposalRejected, match="protected"):
        proposal_from_strands_candidate(protected_view, parent)

    outside_view = _FakeView(
        "x", 1, {"custom_surface": 1}, {"custom_surface": {"old": None, "new": 1}}
    )
    with pytest.raises(ProposalRejected, match="non-searchable"):
        proposal_from_strands_candidate(outside_view, parent)

    # Capability gap: the adapter declares resume only; an undeclared required
    # capability is rejected before any call (A01), never silently dropped.
    caps = _session(Path("/nonexistent-f08")).capabilities()
    assert caps.supported == frozenset({CAP_RESUME})
    with pytest.raises(UnsupportedCapability, match="cancel"):
        caps.require(frozenset({CAP_CANCEL}))
    evidence["capabilities"] = sorted(caps.supported)


def test_bridge_rejects_anomalous_output(tmp_path, evidence):
    parent = _parent()
    cases = [
        # Shape anomalies must be rejected by the bridge itself, so they are
        # built outside _FakeView (whose constructor normalizes mappings).
        ("values-not-mapping", SimpleNamespace(values="not-a-map", changed={})),
        (
            "changed-not-mapping",
            SimpleNamespace(
                values={"model_ref": "candidate"}, changed={"model_ref": 3}
            ),
        ),
        (
            "changed-key-missing-in-values",
            _FakeView(
                "x",
                1,
                {"model_ref": "candidate"},
                {"prompt_ref": {"old": "a", "new": "b"}},
            ),
        ),
        (
            "changed-entry-without-new",
            _FakeView(
                "x", 1, {"model_ref": "candidate"}, {"model_ref": {"old": "base"}}
            ),
        ),
        (
            "non-finite-value",
            _FakeView(
                "x",
                1,
                {"model_ref": math.nan},
                {"model_ref": {"old": "base", "new": math.nan}},
            ),
        ),
    ]
    for label, view in cases:
        with pytest.raises((ValueError, ProposalRejected)):
            proposal_from_strands_candidate(view, parent)

    # A champion the saved run does not contain is anomalous output: the
    # session must reject it through ask(), never fabricate a proposal.
    store = SqliteStore(tmp_path / "anom.sqlite")
    try:
        base_dir = tmp_path / "runs"
        run_dir = base_dir / "harness-e8-000001-fake"
        run_dir.mkdir(parents=True)
        ghost = _FakeRunResult(
            run_dir,
            "base-id",
            "ghost-id",
            [_FakeView("base-id", 0, {"model_ref": "base"}, {})],
            rollouts_spent=1,
        )
        ghost.to_file(run_dir / "result.json")
        session = _session(base_dir, sdk_module=_fake_sdk_module())
        session.resume_study(store, "e8")
        with pytest.raises(ValueError, match="champion"):
            session.ask(_parent(), {})
        evidence["anomalous_cases"] = [label for label, _ in cases] + ["ghost-champion"]
    finally:
        store.close()


def test_session_rejects_protected_context_before_any_sdk_run(tmp_path, evidence):
    store = SqliteStore(tmp_path / "protected.sqlite")
    try:
        session = _session(tmp_path / "runs", sdk_module=_fake_sdk_module())
        session.resume_study(store, "e8")
        with pytest.raises(ValueError, match="protected"):
            session.ask(_parent(), {"quality_floor": 0.5})
        assert _FakeStrandsOptimizer.runs_created == 0  # SDK never touched
        assert store.list_trial_bindings("e8") == []  # nothing recorded
    finally:
        store.close()


def test_session_propagates_sdk_failure_without_promising(tmp_path, evidence):
    class ExplodingOptimizer(_FakeStrandsOptimizer):
        def run(self):
            raise KeyboardInterrupt("killed mid-search")

    store = SqliteStore(tmp_path / "explode.sqlite")
    try:
        session = _session(
            tmp_path / "runs",
            sdk_module=SimpleNamespace(
                Optimizer=ExplodingOptimizer, OptimizationResult=_FakeRunResult
            ),
        )
        session.resume_study(store, "e8")
        with pytest.raises(KeyboardInterrupt):
            session.ask(_parent(), {})
        assert store.list_trial_bindings("e8") == []  # no binding for a failed ask
    finally:
        store.close()


# --------------------------------------------------------------------------
# offline: resume tracking (F01/F02 binding path over the SDK run directory).
# --------------------------------------------------------------------------


def test_session_resume_reuses_saved_result_without_new_rollouts(tmp_path, evidence):
    store = SqliteStore(tmp_path / "platform.sqlite")
    try:
        base_dir = tmp_path / "runs"
        parent = _parent()

        first = _session(base_dir, sdk_module=_fake_sdk_module())
        first.resume_study(store, "e8")
        proposal = first.ask(parent, {})
        assert proposal.changed_fields == ("model_ref",)
        bindings = store.list_trial_bindings("e8")
        assert len(bindings) == 1
        assert bindings[0].state == "ASK_PENDING"
        assert bindings[0].upstream_number == 1

        attached = first.attach_trial_binding(
            experiment_id="e8",
            request_id="req-1",
            trial_id="trial-1",
            candidate_hash="candidate-hash-1",
            proposal=proposal,
        )
        assert attached is not None and attached.state == "PROPOSED"

        report = EvaluationReport(quality=0.9, gate_status="PASS", evidence_id="ev-1")
        first.tell(proposal, report)
        intent = store.get_feedback_intent(attached.binding_id)
        assert intent is not None and intent.state == "TOLD"
        assert intent.value == 0.9  # valueless failures stay apart from 0.0

        runs_after_first = _FakeStrandsOptimizer.runs_created
        settled_before = store.budget_snapshot("e8")["settled_total"]

        # Second "process": same store and run root, fresh session object.
        second = _session(base_dir, sdk_module=_fake_sdk_module())
        second.resume_study(store, "e8")
        outcome = second.reconcile(store, "e8")
        assert outcome.told == (attached.binding_id,)
        assert outcome.sent == ()  # Strands has no external trial-notification API
        assert outcome.best_candidate_hash == "candidate-hash-1"
        assert outcome.best_upstream_number == 1
        assert outcome.best_value == 0.9
        assert outcome.held == ()

        reused = second.ask(parent, {})
        assert reused.to_payload() == proposal.to_payload()
        assert _FakeStrandsOptimizer.runs_created == runs_after_first  # no new run
        assert _FakeStrandsOptimizer.resumes == 1  # reopened the saved run
        assert len(list(base_dir.glob("harness-e8-*"))) == 1  # no fork
        assert len(store.list_trial_bindings("e8")) == 1  # idempotent binding
        assert store.budget_snapshot("e8")["settled_total"] == settled_before  # R08
        evidence.update(
            runs_created=runs_after_first,
            resumes=_FakeStrandsOptimizer.resumes,
            rollouts_spent=second.last_result().rollouts_spent,
            best_value=outcome.best_value,
        )
    finally:
        store.close()


def test_session_refuses_spec_mismatch_missing_run_dir_and_ambiguous_dirs(
    tmp_path, evidence
):
    store = SqliteStore(tmp_path / "platform.sqlite")
    try:
        base_dir = tmp_path / "runs"
        first = _session(base_dir, sdk_module=_fake_sdk_module())
        first.resume_study(store, "e8")
        first.ask(_parent(), {})
        run_dirs = sorted(base_dir.glob("harness-e8-*"))
        assert len(run_dirs) == 1

        # A changed search spec must not fall back to a new run.
        changed = _session(
            base_dir,
            sdk_module=_fake_sdk_module(),
            space={
                "model_ref": _FakeMarker(
                    default="base", options=["base", "candidate", "other"]
                )
            },
        )
        with pytest.raises(SearchSpecMismatchError):
            changed.resume_study(store, "e8")

        # A deleted bound run directory is deletion, never a creation licence.
        shutil.rmtree(run_dirs[0])
        second = _session(base_dir, sdk_module=_fake_sdk_module())
        with pytest.raises(StudyMissingError):
            second.resume_study(store, "e8")

        # Two run directories under one study name are ambiguous: hold.
        (base_dir / "harness-e8-000001-fake").mkdir()
        (base_dir / "harness-e8-000002-fake").mkdir()
        third = _session(base_dir, sdk_module=_fake_sdk_module())
        with pytest.raises(RuntimeError, match="ambiguous"):
            third.resume_study(store, "e8")
        evidence["refused"] = ["spec-mismatch", "missing-run-dir", "ambiguous-run-dirs"]
    finally:
        store.close()


def test_unknown_cost_holds_reservation_and_does_not_promote(tmp_path, evidence):
    store = _make_experiment_store(tmp_path)
    try:
        session = _session(
            tmp_path / "runs", sdk_module=_fake_sdk_module()
        )  # cost unknown
        session.resume_study(store, "e8")
        app, runner, budget = _make_app(tmp_path, store, session)
        result = app.run_executable("e8")

        assert result.gate_status == "INCONCLUSIVE"
        assert "unknown_cost" in result.reasons
        assert budget.hold_calls == 1  # candidate's unknown cost is held, never free
        assert budget.settle_calls == 1  # only the baseline settled; candidate did not
        assert runner.calls == 2  # both baseline tasks ran; the candidate never did
        bindings = store.list_trial_bindings("e8")
        assert len(bindings) == 1 and bindings[0].state == "PROPOSED"
        assert (
            store.get_feedback_intent(bindings[0].binding_id) is None
        )  # tell unreached
        evidence.update(
            gate=result.gate_status,
            reasons=list(result.reasons),
            hold_calls=budget.hold_calls,
        )
    finally:
        store.close()


# --------------------------------------------------------------------------
# real-SDK category: pinned venv, deterministic offline task, zero model calls.
# --------------------------------------------------------------------------


def _pinned_strands_sdk():
    strands_evals = pytest.importorskip("strands_evals")
    from importlib.metadata import version

    found = version("strands-agents-evals")
    assert found == "1.14.0", (
        f"pinned strands-agents-evals==1.14.0 required, found {found}"
    )
    return strands_evals


def _real_sdk_setup():
    """The F08 small task: deterministic strings, Contains evaluator, TPE only.

    The SDK task scores 0 for the baseline (model_ref=base -> "BAD") and 1 for
    any candidate (model_ref != base -> "GOOD"), so the search has a winner
    without a single model call.  Space keys stay inside ALLOWED_SEARCH_FIELDS
    and avoid scalar policy surfaces the local sandbox rejects.
    """

    from strands_evals.case import Case
    from strands_evals.evaluators.deterministic import Contains
    from strands_evals.experiment import Experiment
    from strands_evals.optimization.declaration.markers import OneOf
    from strands_evals.optimization.setup.budget import Budget
    from strands_evals.optimization.setup.splits import Split

    cases = [
        Case(name=f"case-{i}", input=f"question-{i}", expected_output=f"answer-{i}")
        for i in range(4)
    ]
    experiment = Experiment(cases=cases, evaluators=[Contains("GOOD")])
    space = {"model_ref": OneOf("base", "candidate", default="base")}

    def build_task(ctx):
        values = ctx.values

        def task(case):
            model_ref = values["model_ref"]
            verdict = "GOOD" if model_ref != "base" else "BAD"
            return f"{verdict}:{model_ref}:{case.input}"

        return task

    split = Split(train=[cases[0], cases[1]], validation=[cases[2]], test=[cases[3]])
    budget = Budget(max_rollouts=80, max_iterations=1)
    return experiment, space, build_task, split, budget


def test_real_sdk_offline_run_converts_champion_to_full_config(tmp_path, evidence):
    _pinned_strands_sdk()
    experiment, space, build_task, split, budget = _real_sdk_setup()
    store = SqliteStore(tmp_path / "platform.sqlite")
    try:
        session = StrandsStudySession(
            experiment=experiment,
            space=space,
            build_task=build_task,
            base_dir=tmp_path / "runs",
            seed=0,
            split=split,
            budget=budget,
            proposals_per_iteration=2,
        )
        session.resume_study(store, "e8")
        binding = store.get_study_binding("e8", "strands_evals")
        assert binding is not None
        assert binding.sdk_version == "1.14.0"  # pinned-version evidence

        parent = _parent()
        proposal = session.ask(parent, {})

        assert proposal.optimizer_source == "strands_evals"
        assert proposal.parent_hash == parent.hash
        assert proposal.changed_fields == ("model_ref",)
        assert proposal.to_payload() == {"model_ref": "candidate"}
        assert (
            proposal.cost_breakdown is not None
            and proposal.cost_breakdown.has_unknown()
        )

        version = full_config_from_strands(parent, proposal)
        reimported = import_candidate_config(
            version.to_payload(), expected_hash=version.hash
        )
        assert reimported.hash == version.hash

        # The SDK ran offline: rollouts happened, model calls did not.
        result = session.last_result()
        assert result.rollouts_spent > 0
        assert result.cost.total.model_calls == 0
        champion = result.candidates[result.validation.champion_id]
        assert champion.number == 1
        assert result.baseline_id != result.validation.champion_id
        evidence.update(
            sdk_version="1.14.0",
            input_digest=canonical_hash(
                {
                    "space": {"model_ref": ["base", "candidate"]},
                    "cases": [case.name for case in experiment.cases],
                }
            ),
            proposal_hash=canonical_hash(proposal.to_payload()),
            candidate_hash=version.hash,
            champion_id=result.validation.champion_id,
            rollouts_spent=result.rollouts_spent,
            model_calls=result.cost.total.model_calls,
            search_digest=session.search_digest(),
        )
    finally:
        store.close()


def test_real_sdk_execution_independent_evaluation_and_resume_tracking(
    tmp_path, evidence
):
    _pinned_strands_sdk()
    experiment, space, build_task, split, budget = _real_sdk_setup()
    store = _make_experiment_store(tmp_path)
    try:
        session = StrandsStudySession(
            experiment=experiment,
            space=space,
            build_task=build_task,
            base_dir=tmp_path / "runs",
            seed=0,
            split=split,
            budget=budget,
            proposals_per_iteration=2,
            cost_breakdown=_COST_KNOWN,  # operator-declared; SDK usage is unpriced
        )
        session.resume_study(store, "e8")
        app_a, runner_a, _budget_a = _make_app(tmp_path, store, session)
        result_a = app_a.run_executable("e8")

        assert result_a.gate_status == "PASS"  # independent evaluation passed
        assert result_a.candidate_hash is not None
        assert runner_a.calls >= 1
        bindings = store.list_trial_bindings("e8")
        assert len(bindings) == 1
        assert bindings[0].state == "TOLD"
        intent = store.get_feedback_intent(bindings[0].binding_id)
        assert intent is not None and intent.state == "TOLD"

        runs_root = tmp_path / "runs"
        saved_result = json.loads(
            next(runs_root.glob("harness-e8-*/result.json")).read_text()
        )
        rollouts_before = saved_result["rollouts_spent"]
        settled_before = store.budget_snapshot("e8")["settled_total"]
        trials_before = len(store.list_trials("e8"))
        run_dirs_before = len(list(runs_root.glob("harness-e8-*")))

        # Second "process": reopen the bound run, reconcile, reuse the settled
        # trial — no new SDK rollouts, no new charges, no re-execution.
        session_b = StrandsStudySession(
            experiment=experiment,
            space=space,
            build_task=build_task,
            base_dir=runs_root,
            seed=0,
            split=split,
            budget=budget,
            proposals_per_iteration=2,
            cost_breakdown=_COST_KNOWN,
        )
        session_b.resume_study(store, "e8")
        app_b, runner_b, budget_b = _make_app(tmp_path, store, session_b)
        result_b = app_b.run_executable("e8")

        assert result_b.gate_status == "PASS"
        assert result_b.candidate_hash == result_a.candidate_hash
        assert runner_b.calls == 0  # baseline reused, candidate not re-executed
        assert budget_b.settle_calls == 0 and budget_b.hold_calls == 0
        assert store.budget_snapshot("e8")["settled_total"] == settled_before  # R08
        assert len(store.list_trials("e8")) == trials_before
        assert len(list(runs_root.glob("harness-e8-*"))) == run_dirs_before == 1
        probe = _reconciliation_probe(store, "e8")
        assert probe["told"]
        evidence.update(
            gate_a=result_a.gate_status,
            gate_b=result_b.gate_status,
            candidate_hash=result_a.candidate_hash,
            rollouts_spent=rollouts_before,
            settled_total=settled_before,
            trials=trials_before,
            run_dirs=run_dirs_before,
        )
    finally:
        store.close()


def test_real_sdk_resume_reopens_bound_run_dir_and_rejects_protected_context(
    tmp_path, evidence
):
    _pinned_strands_sdk()
    experiment, space, build_task, split, budget = _real_sdk_setup()
    store = SqliteStore(tmp_path / "platform.sqlite")
    try:
        base_dir = tmp_path / "runs"
        parent = _parent()
        first = StrandsStudySession(
            experiment=experiment,
            space=space,
            build_task=build_task,
            base_dir=base_dir,
            seed=0,
            split=split,
            budget=budget,
            proposals_per_iteration=2,
        )
        first.resume_study(store, "e8")
        proposal_a = first.ask(parent, {})
        run_dirs = sorted(base_dir.glob("harness-e8-*"))
        assert len(run_dirs) == 1
        rollouts_before = first.last_result().rollouts_spent

        second = StrandsStudySession(
            experiment=experiment,
            space=space,
            build_task=build_task,
            base_dir=base_dir,
            seed=0,
            split=split,
            budget=budget,
            proposals_per_iteration=2,
        )
        second.resume_study(store, "e8")
        assert second.run_dir() == run_dirs[0]  # bound run reopened, not recreated
        proposal_b = second.ask(parent, {})
        assert proposal_b.to_payload() == proposal_a.to_payload()  # champion reused
        assert second.last_result().rollouts_spent == rollouts_before  # no new rollouts
        assert len(list(base_dir.glob("harness-e8-*"))) == 1  # no fork

        # Protected context is refused before the SDK is touched.
        third = StrandsStudySession(
            experiment=experiment,
            space=space,
            build_task=build_task,
            base_dir=base_dir,
            seed=0,
            split=split,
            budget=budget,
            proposals_per_iteration=2,
        )
        third.resume_study(store, "e8")
        with pytest.raises(ValueError, match="protected"):
            third.ask(parent, {"quality_floor": 0.5})
        assert len(list(base_dir.glob("harness-e8-*"))) == 1
        evidence.update(rollouts_spent=rollouts_before, run_dirs=1)
    finally:
        store.close()


def test_real_sdk_missing_run_dir_refuses_recreation(tmp_path, evidence):
    _pinned_strands_sdk()
    experiment, space, build_task, split, budget = _real_sdk_setup()
    store = SqliteStore(tmp_path / "platform.sqlite")
    try:
        base_dir = tmp_path / "runs"
        parent = _parent()
        first = StrandsStudySession(
            experiment=experiment,
            space=space,
            build_task=build_task,
            base_dir=base_dir,
            seed=0,
            split=split,
            budget=budget,
            proposals_per_iteration=2,
        )
        first.resume_study(store, "e8")
        first.ask(parent, {})
        run_dirs = list(base_dir.glob("harness-e8-*"))
        assert len(run_dirs) == 1
        shutil.rmtree(run_dirs[0])  # the bound run vanished

        second = StrandsStudySession(
            experiment=experiment,
            space=space,
            build_task=build_task,
            base_dir=base_dir,
            seed=0,
            split=split,
            budget=budget,
            proposals_per_iteration=2,
        )
        with pytest.raises(StudyMissingError):
            second.resume_study(store, "e8")
        assert len(list(base_dir.glob("harness-e8-*"))) == 0  # never recreated
    finally:
        store.close()


# --------------------------------------------------------------------------
# Regression guard: the existing client-injected contract stays intact.
# --------------------------------------------------------------------------


def test_existing_client_contract_unchanged():
    class _Client:
        def propose(self, parent, context):
            return {"prompt_ref": "candidate"}

    optimizer = StrandsEvalsOptimizer(_Client())
    proposal = optimizer.ask(CandidateVersion(config={"model_ref": "base"}), {})
    assert proposal.optimizer_source == "strands_evals"
    assert proposal.changed_fields == ("prompt_ref",)
