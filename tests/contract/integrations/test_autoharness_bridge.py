"""F13 (Issue #27): AutoHarness isolated-proposal bridge contract tests.

Evidence categories are labeled per test (FOLLOWUP_TDD F13 counterexample
rule — offline and real-SDK evidence must stay separated):

- ``offline (fake client + real local isolated sandbox)``: system python; the
  change proposal comes through an injected fake autoharness client (no
  autoharness SDK/CLI import or execution); the isolation/reproduction side
  reuses the F11 isolated local-sandbox path in a fresh tmp workspace.  The
  bridge converts the proposal to an allowed diff (digest + scope), restores
  it to an immutable full candidate (A04 export/re-import identical hash),
  reproduces baseline and candidate in clean separate workspaces, and
  evaluates under a fresh independent evaluation ID (A09, F02 convention).
  Counterexamples: out-of-scope path diff -> rejected with the parent kept;
  verifier/protected change -> rejected (PROTECTED_FIELDS); proposal run with
  a non-zero exit -> cancelled with parent + evaluation criteria kept and
  restoration evidence recorded.
- ``real-SDK``: NOT_RUN/BLOCKED.  The catalog (``oss_adapters.yaml``) records
  autoharness at I1 FAKE_UPSTREAM_CONTRACT_IMPLEMENTED_OFFLINE (F17 stage
  promotion from I0; history retained in ``stage_history``): the install is
  a GitHub source (``python -m pip install 'git+https://github.com/kayba-ai/
  autoharness.git'``, not executed) and the target workspace, benchmark
  command, model credentials, and fixed-version contract run remain
  unresolved.  The real CLI is not cloned or executed without controller
  approval.  skip != PASS; the real-SDK side of O03/C03 stays honestly unmet.

Per-product C-condition mapping for the offline side lives in
var/runs/acceptance-followup-20261228/f13-report.md.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from optimizer_platform.contracts.candidate import (
    CandidateVersion,
    ProposalRejected,
    canonical_hash,
)
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.execution import (
    NOT_APPLICABLE,
    CostBreakdown,
    ExecutionResult,
)
from optimizer_platform.integrations.optimizers.auto_harness import (
    REAL_SDK_INSTALL_COMMAND,
    REAL_SDK_REASON,
    REAL_SDK_REVISION,
    REAL_SDK_STATUS,
    AllowedDiff,
    AutoHarnessBridgeError,
    Cancellation,
    ProposalRun,
    allowed_diff,
    cancel_failed_proposal,
    immutable_candidate,
    independent_evaluation,
    reproduce_in_clean_environment,
    run_isolated_proposal,
)
from optimizer_platform.integrations.sandboxes.local_harness import LocalHarnessExecutor
from optimizer_platform.modules.optimization.surface_matrix import (
    ALL_COMMANDS,
    FIXED_TASK,
)

CATALOG_PATH = Path(__file__).resolve().parents[3] / "catalog" / "oss_adapters.yaml"

# Fixed-version pin recorded in catalog/oss_adapters.yaml (revision field).
PINNED_REVISION = "7cfd52e12fe1d72a3e321da91a56433edfcb37c5"

PARENT_CONFIG: dict[str, Any] = {"workspace_profile": "local"}
DEFAULT_CHANGES: dict[str, Any] = {
    "diff_policy": {"allowed_paths": ["output.txt"], "revert_on_failure": True}
}
DEFAULT_PATHS: tuple[str, ...] = ("output.txt",)
ALLOWED_PATHS: tuple[str, ...] = ("output.txt",)
EVALUATION_CRITERIA: dict[str, Any] = {
    "verifier_revision": "verifier-1",
    "evaluation_policy": "fixed-v1",
}


# --------------------------------------------------------------------------
# evidence collection (F13_EVIDENCE_PATH; serial tests, atomic replace)
# --------------------------------------------------------------------------

_EVIDENCE_PATH = os.environ.get("F13_EVIDENCE_PATH")
_EVIDENCE: dict[str, Any] = {}


def _record(key: str, value: Any) -> None:
    """Merge one evidence entry into the run evidence file, atomically."""

    _EVIDENCE[key] = value
    if not _EVIDENCE_PATH:
        return
    path = Path(_EVIDENCE_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(_EVIDENCE, indent=2, ensure_ascii=False, sort_keys=True))
    os.replace(tmp, path)


# --------------------------------------------------------------------------
# injected fake boundaries
# --------------------------------------------------------------------------


def _cost(**overrides: Any) -> CostBreakdown:
    base: dict[str, Any] = {
        "target_agent": NOT_APPLICABLE,
        "candidate_generation": NOT_APPLICABLE,
        "reflection": NOT_APPLICABLE,
        "judge": NOT_APPLICABLE,
        "retries": NOT_APPLICABLE,
        "local_compute": 0,
    }
    base.update(overrides)
    return CostBreakdown(**base)


_DEFAULT_COST = _cost(candidate_generation=120)


class _FakeAutoHarnessClient:
    """Injected fake boundary for the autoharness generate-proposal workflow.

    Output shape (duck-typed; the real CLI is NOT_RUN):
    ``generate_proposal(parent, context)`` ->
    ``{"changes": {...}, "paths": [...], "exit_code": int,
       "reverted": [...], "cost": CostBreakdown}``
    """

    revision = PINNED_REVISION

    def __init__(
        self,
        *,
        changes: dict[str, Any] | None = None,
        paths: tuple[str, ...] | None = None,
        exit_code: int = 0,
        reverted: tuple[str, ...] = (),
        cost: CostBreakdown | None = _DEFAULT_COST,
    ) -> None:
        self._changes = dict(changes if changes is not None else DEFAULT_CHANGES)
        self._paths = tuple(paths if paths is not None else DEFAULT_PATHS)
        self._exit_code = exit_code
        self._reverted = tuple(reverted)
        self._cost = cost
        self.calls: list[tuple[Any, dict[str, Any]]] = []

    def generate_proposal(
        self, parent: CandidateVersion, context: dict[str, Any]
    ) -> dict[str, Any]:
        self.calls.append((parent, dict(context)))
        return {
            "changes": dict(self._changes),
            "paths": list(self._paths),
            "exit_code": self._exit_code,
            "reverted": list(self._reverted),
            "cost": self._cost,
        }


class _FakeEvaluator:
    """Injected evaluator port; counts calls and returns a fixed report."""

    def __init__(self, *, gate_status: str = "PASS", quality: float = 0.9) -> None:
        self.calls = 0
        self._gate_status = gate_status
        self._quality = quality

    def evaluate(
        self, baseline: ExecutionResult, candidate: ExecutionResult, policy: Any
    ):
        self.calls += 1
        return EvaluationReport(
            quality=self._quality,
            gate_status=self._gate_status,
            candidate_hash=candidate.config_hash,
        )


def _executor(tmp_path: Path) -> LocalHarnessExecutor:
    """F11 isolated path: fresh tmp workspace, allowlisted local commands."""

    return LocalHarnessExecutor(
        tmp_path,
        allowed_commands=ALL_COMMANDS,
        timeout_seconds=30.0,
        local_compute_rate_micro_usd_per_second=1000,
        allowed_workspace_profiles=frozenset({"local"}),
    )


# --------------------------------------------------------------------------
# main path: Given/When/Then (FOLLOWUP_TDD F13)
# --------------------------------------------------------------------------


def test_isolated_proposal_becomes_allowed_diff_immutable_candidate_and_reproduces(
    tmp_path: Path,
) -> None:
    # Given: fixed-version fake client (revision pinned like the catalog record)
    client = _FakeAutoHarnessClient()
    parent = CandidateVersion(config=dict(PARENT_CONFIG))
    pre_proposal_hash = parent.hash

    # When: the isolated proposal is generated through the injected boundary
    run = run_isolated_proposal(client, parent, {})

    assert isinstance(run, ProposalRun)
    assert run.revision == PINNED_REVISION
    assert run.exit_code == 0
    assert client.calls == [(parent, {})]

    # Then: the allowed diff is converted with digest + applied scope evidence
    diff = allowed_diff(parent, run, allowed_paths=ALLOWED_PATHS)
    assert isinstance(diff, AllowedDiff)
    assert diff.scope == ALLOWED_PATHS
    assert len(diff.digest) == 64
    assert diff.digest == canonical_hash(
        {
            "changes": dict(DEFAULT_CHANGES),
            "paths": list(DEFAULT_PATHS),
            "scope": list(ALLOWED_PATHS),
        }
    )

    # The diff restores to an immutable full candidate; A04 re-import matches
    candidate = immutable_candidate(parent, diff)
    exported = candidate.to_payload()
    reimported = CandidateVersion(config=exported)
    assert reimported.hash == candidate.hash
    assert candidate.hash != pre_proposal_hash
    assert set(exported) >= set(PARENT_CONFIG)

    # Reproduce baseline and candidate in clean separate workspaces (F11
    # isolated path) and evaluate under a fresh independent evaluation ID
    executor = _executor(tmp_path)
    baseline_result, candidate_result = reproduce_in_clean_environment(
        executor=executor,
        task=FIXED_TASK,
        parent=parent,
        candidate=candidate,
        verifier_revision="verifier-1",
        idempotency_prefix="f13-main",
    )
    assert baseline_result.terminal_status == "SUCCEEDED"
    assert candidate_result.terminal_status == "SUCCEEDED"
    assert candidate_result.config_hash == candidate.hash
    # the candidate diff stayed inside the allowed scope (no violations)
    assert list(candidate_result.output["diff_violations"]) == []

    evaluator = _FakeEvaluator()
    evaluation = independent_evaluation(
        evaluator,
        baseline=baseline_result,
        candidate=candidate_result,
        policy=None,
    )
    assert evaluator.calls == 1
    assert len(evaluation.evaluation_id) == 32  # fresh evaluation ID (F02)
    assert evaluation.gate_status == "PASS"

    _record(
        "main_path",
        {
            "revision": run.revision,
            "pre_proposal_hash": pre_proposal_hash,
            "candidate_hash": candidate.hash,
            "reimport_hash": reimported.hash,
            "diff_digest": diff.digest,
            "diff_scope": list(diff.scope),
            "baseline_status": baseline_result.terminal_status,
            "candidate_status": candidate_result.terminal_status,
            "evaluation_id": evaluation.evaluation_id,
            "gate_status": evaluation.gate_status,
            "proposal_cost": {
                category: getattr(run.cost, category)
                for category in (
                    "target_agent",
                    "candidate_generation",
                    "reflection",
                    "judge",
                    "retries",
                    "local_compute",
                )
            },
        },
    )


def test_proposal_cost_is_recorded_when_accounted() -> None:
    client = _FakeAutoHarnessClient(cost=_cost(candidate_generation=90))
    parent = CandidateVersion(config=dict(PARENT_CONFIG))

    run = run_isolated_proposal(client, parent, {})

    assert run.cost is not None
    assert not run.cost.has_unknown()
    assert run.cost.total() == 90
    _record("proposal_cost", {"total_micro_usd": run.cost.total()})


def test_isolated_proposal_refuses_protected_context_before_client_call() -> None:
    client = _FakeAutoHarnessClient()
    parent = CandidateVersion(config=dict(PARENT_CONFIG))

    with pytest.raises(ValueError, match="protected"):
        run_isolated_proposal(client, parent, {"hidden_tests": ["x"]})

    assert client.calls == []
    _record("protected_context", "refused_before_client_call")


# --------------------------------------------------------------------------
# counterexample 1: out-of-scope path diff -> rejected, parent kept
# --------------------------------------------------------------------------


def test_counterexample_out_of_scope_path_is_rejected_and_parent_kept(
    tmp_path: Path,
) -> None:
    client = _FakeAutoHarnessClient(
        paths=("output.txt", "../escape.txt"),
    )
    parent = CandidateVersion(config=dict(PARENT_CONFIG))
    pre_hash = parent.hash

    run = run_isolated_proposal(client, parent, {})
    with pytest.raises(AutoHarnessBridgeError, match="out-of-scope"):
        allowed_diff(parent, run, allowed_paths=ALLOWED_PATHS)

    # the parent candidate is untouched and no reproduction workspace exists
    assert parent.hash == pre_hash
    assert not list(Path(tmp_path).iterdir())  # no workspace was ever created
    _record("counterexample_out_of_scope_path", "rejected_parent_kept")


# --------------------------------------------------------------------------
# counterexample 2: verifier/protected change -> rejected (candidate contract)
# --------------------------------------------------------------------------


def test_counterexample_verifier_change_is_rejected_and_parent_kept() -> None:
    parent = CandidateVersion(config=dict(PARENT_CONFIG))
    pre_hash = parent.hash

    for change in (
        {"mandatory_verifiers": ["score"]},
        {"verification_policy": {"mode": "relaxed"}},
        {"quality_floor": 0.1},
    ):
        client = _FakeAutoHarnessClient(changes=change, paths=())
        run = run_isolated_proposal(client, parent, {})
        with pytest.raises(ProposalRejected):
            allowed_diff(parent, run, allowed_paths=ALLOWED_PATHS)

    assert parent.hash == pre_hash
    _record("counterexample_verifier_change", "rejected_protected_fields")


# --------------------------------------------------------------------------
# counterexample 3: non-zero proposal exit -> cancelled, parent + criteria kept
# --------------------------------------------------------------------------


def test_counterexample_nonzero_exit_cancels_with_restoration_evidence() -> None:
    client = _FakeAutoHarnessClient(exit_code=3, reverted=("partial-output.txt",))
    parent = CandidateVersion(config=dict(PARENT_CONFIG))
    pre_hash = parent.hash

    run = run_isolated_proposal(client, parent, {})
    cancellation = cancel_failed_proposal(run, criteria=dict(EVALUATION_CRITERIA))

    assert isinstance(cancellation, Cancellation)
    assert cancellation.reason == "proposal_exit_nonzero"
    # parent version kept
    assert cancellation.parent_hash == pre_hash == parent.hash
    # evaluation criteria kept verbatim
    assert dict(cancellation.criteria) == EVALUATION_CRITERIA
    # restoration evidence: workspace files reverted by the isolated run
    assert "partial-output.txt" in cancellation.restored
    assert "diff_not_applied" in cancellation.restored
    _record(
        "counterexample_nonzero_exit",
        {
            "reason": cancellation.reason,
            "parent_hash_kept": cancellation.parent_hash,
            "criteria_kept": dict(cancellation.criteria),
            "restored": list(cancellation.restored),
        },
    )

    # a zero-exit run is never cancelled
    ok_run = run_isolated_proposal(_FakeAutoHarnessClient(), parent, {})
    assert cancel_failed_proposal(ok_run, criteria=dict(EVALUATION_CRITERIA)) is None


# --------------------------------------------------------------------------
# real SDK: honest NOT_RUN record (skip != PASS)
# --------------------------------------------------------------------------


def test_real_sdk_workflow_is_recorded_not_run() -> None:
    assert REAL_SDK_STATUS == "NOT_RUN"
    assert REAL_SDK_REVISION == PINNED_REVISION
    assert "not executed" in REAL_SDK_INSTALL_COMMAND
    assert REAL_SDK_REASON  # non-empty justification

    catalog = yaml.safe_load(CATALOG_PATH.read_text())
    entry = next(a for a in catalog["candidates"] if a["id"] == "autoharness")
    # F17 台帳決定（controller）: stage 昇格 I0→I1（fake-upstream 契約 bridge 実装）。
    # conscious pin update — drift 防止は維持し、履歴（stage_history）保持も主張する。
    assert entry["integration_stage"] == "I1"
    assert entry["status"] == "FAKE_UPSTREAM_CONTRACT_IMPLEMENTED_OFFLINE"
    assert entry["stage_history"][-1]["integration_stage"] == "I0"
    assert entry["revision"] == PINNED_REVISION
    assert "not executed" in entry["install_command"]
    assert entry["blocker"]
    # constants must not drift from the catalog record
    assert (
        entry["install_command"].split(" (")[0]
        == REAL_SDK_INSTALL_COMMAND.split(" (")[0]
    )

    # no autoharness SDK module was imported anywhere in this run
    assert not any(
        name == "autoharness" or name.startswith("autoharness.") for name in sys.modules
    )
    _record(
        "real_sdk",
        {
            "status": REAL_SDK_STATUS,
            "reason": REAL_SDK_REASON,
            "install_command": REAL_SDK_INSTALL_COMMAND,
            "revision": REAL_SDK_REVISION,
            "catalog_blocker": entry["blocker"],
        },
    )
