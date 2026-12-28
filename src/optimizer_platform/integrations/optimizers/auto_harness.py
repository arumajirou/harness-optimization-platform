"""AutoHarness optimizer contract adapter (repository/API NOT_RUN).

F13 (Issue #27): isolate autoharness change proposals and evaluate only the
allowed diff.  Real SDK/CLI execution is NOT_RUN/BLOCKED — the catalog
(``catalog/oss_adapters.yaml``) records autoharness at I0
(OFFICIAL_CONTRACT_REVIEWED_NOT_IMPLEMENTED): the install is a GitHub source
(``python -m pip install 'git+https://github.com/kayba-ai/autoharness.git'``,
not executed) and the target workspace, benchmark command, model credentials,
and fixed-version contract run remain unresolved.  The real CLI is not cloned
or executed without controller approval.

The bridge below is SDK-, DB- and integration-independent: the proposal
client, executor (isolated reproduction) and evaluator are injected and only
platform contracts are used.  It converts an isolated change proposal to an
allowed diff (path allowlist + digest + applied scope), restores the diff to
an immutable full candidate (A04 export/re-import identical hash),
reproduces baseline and candidate in clean separate workspaces (F11 isolated
local-sandbox path), evaluates under a fresh independent evaluation ID (A09,
F02 convention), and cancels a failed proposal run with the parent version
and evaluation criteria kept plus restoration evidence (DOD: parent と評価基準
は常に保持).
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from optimizer_platform.contracts.candidate import (
    PROTECTED_FIELDS,
    CandidateProposal,
    CandidateVersion,
    canonical_hash,
    export_candidate_config,
    import_candidate_config,
)
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.execution import (
    CostBreakdown,
    ExecutionRequest,
    ExecutionResult,
)
from optimizer_platform.integrations.optimizers.client import ClientOptimizer
from optimizer_platform.modules.optimization.domain import compose_candidate


class AutoHarnessOptimizer(ClientOptimizer):
    source = "auto_harness"


# --------------------------------------------------------------------------
# real SDK status (honest record; skip != PASS)
# --------------------------------------------------------------------------

REAL_SDK_STATUS = "NOT_RUN"
REAL_SDK_REVISION = "7cfd52e12fe1d72a3e321da91a56433edfcb37c5"
REAL_SDK_INSTALL_COMMAND = (
    "python -m pip install 'git+https://github.com/kayba-ai/autoharness.git' "
    "(not executed)"
)
REAL_SDK_REASON = (
    "autoharness install is a GitHub source (not executed; not PyPI) and the "
    "target workspace, benchmark command, model credentials, and "
    "fixed-version contract run are unresolved (catalog/oss_adapters.yaml I0 "
    "blocker); real CLI execution requires controller approval"
)


class AutoHarnessBridgeError(ValueError):
    """An autoharness proposal cannot be converted to an allowed diff."""


# --------------------------------------------------------------------------
# bridge value objects
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class ProposalRun:
    """One isolated generate-proposal run through the injected client."""

    revision: str | None
    parent: CandidateVersion
    changes: Mapping[str, Any]
    paths: tuple[str, ...]
    exit_code: int
    reverted: tuple[str, ...]
    cost: CostBreakdown | None = None


@dataclass(frozen=True)
class AllowedDiff:
    """The proposal reduced to its allowed diff, with digest and scope."""

    changes: Mapping[str, Any]
    paths: tuple[str, ...]
    digest: str
    scope: tuple[str, ...]


@dataclass(frozen=True)
class Cancellation:
    """A failed proposal run: parent + criteria kept, restoration evidenced."""

    reason: str
    parent_hash: str
    criteria: Mapping[str, Any]
    restored: tuple[str, ...]


@dataclass(frozen=True)
class EvaluationOutcome:
    """Independent re-evaluation under a fresh evaluation ID."""

    evaluation_id: str
    gate_status: str
    report: EvaluationReport | None = None


# --------------------------------------------------------------------------
# bridge functions (pure; client/executor/evaluator are injected)
# --------------------------------------------------------------------------


def run_isolated_proposal(
    client: Any, parent: CandidateVersion, context: dict[str, Any]
) -> ProposalRun:
    """Drive the injected client's isolated generate-proposal workflow.

    Refuses protected context before any client call; validates the output
    shape (changes mapping, path list, exit code, reverted list, cost).
    """

    if not isinstance(context, dict):
        raise TypeError("context must be a dict")
    protected = PROTECTED_FIELDS & set(context)
    if protected:
        raise ValueError(
            f"optimizer context contains protected fields: {sorted(protected)}"
        )
    if not callable(getattr(client, "generate_proposal", None)):
        raise AutoHarnessBridgeError(
            "autoharness client must provide a callable generate_proposal method"
        )
    output = client.generate_proposal(parent, dict(context))
    if not isinstance(output, Mapping):
        raise AutoHarnessBridgeError("generate_proposal output must be a mapping")
    changes = output.get("changes")
    if not isinstance(changes, Mapping):
        raise AutoHarnessBridgeError("proposal output must contain a changes mapping")
    paths = output.get("paths", ())
    if not isinstance(paths, (list, tuple)) or any(
        not isinstance(item, str) or not item for item in paths
    ):
        raise AutoHarnessBridgeError(
            "proposal paths must be a list of non-empty strings"
        )
    exit_code = output.get("exit_code", 0)
    if isinstance(exit_code, bool) or not isinstance(exit_code, int):
        raise AutoHarnessBridgeError("proposal exit_code must be an integer")
    reverted = output.get("reverted", ())
    if not isinstance(reverted, (list, tuple)) or any(
        not isinstance(item, str) or not item for item in reverted
    ):
        raise AutoHarnessBridgeError("proposal reverted must be a list of strings")
    cost = output.get("cost")
    if cost is not None and not isinstance(cost, CostBreakdown):
        raise AutoHarnessBridgeError("proposal cost must be a CostBreakdown or None")
    return ProposalRun(
        revision=getattr(client, "revision", None),
        parent=parent,
        changes=dict(changes),
        paths=tuple(paths),
        exit_code=exit_code,
        reverted=tuple(reverted),
        cost=cost,
    )


def cancel_failed_proposal(
    run: ProposalRun, *, criteria: Mapping[str, Any]
) -> Cancellation | None:
    """Cancel a non-zero proposal run; keep parent + evaluation criteria.

    The DOD invariant: a failed proposal never touches the parent version or
    the evaluation criteria, and the isolated run's restoration evidence
    (reverted files + "diff_not_applied") is recorded for audit.
    """

    if run.exit_code == 0:
        return None
    return Cancellation(
        reason="proposal_exit_nonzero",
        parent_hash=run.parent.hash,
        criteria=dict(criteria),
        restored=(*run.reverted, "diff_not_applied"),
    )


def allowed_diff(
    parent: CandidateVersion, run: ProposalRun, *, allowed_paths: Sequence[str]
) -> AllowedDiff:
    """Reduce the proposal to its allowed diff (path allowlist + contract).

    Out-of-scope paths are rejected (the parent stays untouched); the changes
    are validated by the candidate contract, so protected fields (verifier,
    quality floor, mandatory checks, ...) and non-searchable fields raise
    ``ProposalRejected``.  The digest covers changes + paths + applied scope.
    """

    patterns = [str(pattern) for pattern in allowed_paths]
    out_of_scope = sorted(
        path
        for path in run.paths
        if not any(PurePosixPath(path).match(pattern) for pattern in patterns)
    )
    if out_of_scope:
        raise AutoHarnessBridgeError(
            f"proposal touches out-of-scope paths: {out_of_scope}"
        )
    # Candidate contract: protected/non-searchable fields refused (ProposalRejected).
    CandidateProposal(
        optimizer_source="auto_harness",
        parent_hash=parent.hash,
        changed_fields=tuple(run.changes),
        config_diff=dict(run.changes),
    )
    digest = canonical_hash(
        {
            "changes": dict(run.changes),
            "paths": list(run.paths),
            "scope": patterns,
        }
    )
    return AllowedDiff(
        changes=dict(run.changes),
        paths=run.paths,
        digest=digest,
        scope=tuple(patterns),
    )


def immutable_candidate(
    parent: CandidateVersion, diff: AllowedDiff
) -> CandidateVersion:
    """Restore the allowed diff to the full config and prove lossless re-import.

    A04: export -> re-import keeps the identical complete-config hash.  The
    whole config passes the harness validation envelope via compose_candidate.
    """

    proposal = CandidateProposal(
        optimizer_source="auto_harness",
        parent_hash=parent.hash,
        changed_fields=tuple(diff.changes),
        config_diff=dict(diff.changes),
    )
    version = compose_candidate(parent, proposal)
    exported = export_candidate_config(version)
    reimported = import_candidate_config(exported, expected_hash=version.hash)
    if reimported.hash != version.hash:  # defensive; import_candidate_config checks
        raise AutoHarnessBridgeError("autoharness full config re-import mismatch")
    return version


def reproduce_in_clean_environment(
    *,
    executor: Any,
    task: Mapping[str, Any],
    parent: CandidateVersion,
    candidate: CandidateVersion,
    verifier_revision: str | None,
    idempotency_prefix: str,
) -> tuple[ExecutionResult, ExecutionResult]:
    """Reproduce baseline and candidate in clean separate workspaces.

    The injected executor owns isolation (F11 isolated local-sandbox path);
    each run gets a fresh workspace and its own idempotency key.
    """

    if not isinstance(task, Mapping):
        raise TypeError("task must be a mapping")
    runs: list[ExecutionResult] = []
    for label, version in (("baseline", parent), ("candidate", candidate)):
        config = version.to_payload()
        request = ExecutionRequest(
            config_hash=canonical_hash(config),
            task_revision=str(task.get("revision", "")),
            environment_revision=str(task.get("environment_digest", "")),
            idempotency_key=f"{idempotency_prefix}-{label}",
            config=config,
            task=dict(task),
            verifier_revision=verifier_revision,
        )
        result = executor.run(request)
        if not isinstance(result, ExecutionResult):
            raise AutoHarnessBridgeError("executor must return an ExecutionResult")
        runs.append(result)
    return runs[0], runs[1]


def independent_evaluation(
    evaluator: Any,
    *,
    baseline: ExecutionResult,
    candidate: ExecutionResult,
    policy: Any,
) -> EvaluationOutcome:
    """Re-evaluate the reproduced candidate under a fresh evaluation ID (A09)."""

    evaluation_id = uuid.uuid4().hex
    report = evaluator.evaluate(baseline, candidate, policy)
    return EvaluationOutcome(
        evaluation_id=evaluation_id,
        gate_status=report.gate_status,
        report=report,
    )
