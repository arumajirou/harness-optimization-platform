"""Google Harness² optimizer contract adapter (real CLI NOT_RUN).

F12 (Issue #26): Propose–Probe–Compose bridge.  Real SDK/CLI execution is
NOT_RUN/BLOCKED — the catalog records harness2 at I0
(OFFICIAL_CONTRACT_REVIEWED_NOT_IMPLEMENTED): the install is a GitHub-source
editable install (``uv pip install -e '.[render]'``, not executed; not PyPI)
and executor/benchmark dependencies, fixed-version offline run, and result
mapping remain unverified.  The real CLI is not cloned or executed without
controller approval.

The bridge below is SDK-, DB- and integration-independent: the workflow
client is injected and only platform contracts are used.  It restores the
composed stage output to a full config and proves lossless re-import (A04),
re-evaluates the final composed config under a fresh evaluation ID (A09, F02
convention), and promotes only on a passing gate plus generation CAS (R06).
Stage costs stay separated per stage (F02/F05 convention); an unaccounted
probe cost holds the confirmation so the candidate can never promote.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from optimizer_platform.contracts.candidate import (
    PROTECTED_FIELDS,
    CandidateProposal,
    CandidateVersion,
    export_candidate_config,
    import_candidate_config,
)
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.execution import CostBreakdown, ExecutionResult
from optimizer_platform.contracts.harness import HarnessConfig
from optimizer_platform.integrations.optimizers.client import ClientOptimizer
from optimizer_platform.modules.optimization.domain import compose_candidate


class Harness2Optimizer(ClientOptimizer):
    source = "harness2"


# --------------------------------------------------------------------------
# real SDK status (honest record; skip != PASS)
# --------------------------------------------------------------------------

REAL_SDK_STATUS = "NOT_RUN"
REAL_SDK_REVISION = "6868817518876de8fd170c6a8354daca273b6191"
REAL_SDK_INSTALL_COMMAND = "uv pip install -e '.[render]' (not executed)"
REAL_SDK_REASON = (
    "harness2 install is a GitHub-source editable install (not PyPI) and was "
    "not executed; executor/benchmark dependencies, fixed-version offline run, "
    "and result mapping remain unverified (catalog/oss_adapters.yaml I0 "
    "blocker); real CLI execution requires controller approval"
)

WORKFLOW_STAGES: tuple[str, ...] = ("propose", "probe", "compose")


class Harness2BridgeError(ValueError):
    """A Propose–Probe–Compose output cannot be restored to a full config."""


# --------------------------------------------------------------------------
# bridge value objects
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class StageOutcome:
    """One workflow stage: raw output plus its accounted cost (None = unknown)."""

    stage: str
    output: Mapping[str, Any]
    cost: CostBreakdown | None = None


@dataclass(frozen=True)
class WorkflowRun:
    """Propose–Probe–Compose run through the injected client boundary."""

    revision: str | None
    parent: CandidateVersion
    stages: tuple[StageOutcome, ...]

    @property
    def stage_costs(self) -> dict[str, CostBreakdown | None]:
        return {stage.stage: stage.cost for stage in self.stages}

    @property
    def composed_config(self) -> Mapping[str, Any]:
        stage = next((item for item in self.stages if item.stage == "compose"), None)
        config = stage.output.get("config") if stage is not None else None
        if not isinstance(config, Mapping):
            raise Harness2BridgeError("compose stage must return a full config mapping")
        return config


@dataclass(frozen=True)
class Confirmation:
    """Independent re-evaluation of the composed config under a fresh ID."""

    evaluation_id: str
    gate_status: str
    reasons: tuple[str, ...] = ()
    report: EvaluationReport | None = None


@dataclass(frozen=True)
class PromotionDecision:
    promoted: bool
    reason: str


# --------------------------------------------------------------------------
# bridge functions (pure; client/evaluator/promote are injected)
# --------------------------------------------------------------------------


def _as_mapping(value: Any, stage: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise Harness2BridgeError(f"{stage} stage output must be a mapping")
    return value


def _stage_cost(output: Mapping[str, Any], stage: str) -> CostBreakdown | None:
    cost = output.get("cost")
    if cost is None:
        return None  # unaccounted
    if not isinstance(cost, CostBreakdown):
        raise Harness2BridgeError(f"{stage} stage cost must be a CostBreakdown or None")
    return cost


def run_propose_probe_compose(
    client: Any, parent: CandidateVersion, context: dict[str, Any]
) -> WorkflowRun:
    """Drive the injected client's Propose–Probe–Compose workflow.

    Refuses protected context before any client call; validates each stage
    output shape; a compose output that carries only partial-candidate scores
    (no full config) is rejected as score reuse, never silently repaired.
    """

    if not isinstance(context, dict):
        raise TypeError("context must be a dict")
    protected = PROTECTED_FIELDS & set(context)
    if protected:
        raise ValueError(
            f"optimizer context contains protected fields: {sorted(protected)}"
        )
    for method in WORKFLOW_STAGES:
        if not callable(getattr(client, method, None)):
            raise Harness2BridgeError(
                f"harness2 client must provide a callable {method} method"
            )

    propose_out = _as_mapping(client.propose(parent, dict(context)), "propose")
    if not isinstance(propose_out.get("changes"), Mapping):
        raise Harness2BridgeError("propose stage output must contain a changes mapping")
    probe_out = _as_mapping(client.probe(propose_out), "probe")
    if not isinstance(probe_out.get("scores"), Mapping):
        raise Harness2BridgeError("probe stage output must contain a scores mapping")
    compose_out = _as_mapping(client.compose(probe_out), "compose")
    if "config" not in compose_out:
        if {"scores", "score"} & set(compose_out):
            raise Harness2BridgeError(
                "partial candidate score reuse: compose stage must return a full "
                "config, not scores only"
            )
        raise Harness2BridgeError("compose stage output must contain a config mapping")

    stages = (
        StageOutcome("propose", propose_out, _stage_cost(propose_out, "propose")),
        StageOutcome("probe", probe_out, _stage_cost(probe_out, "probe")),
        StageOutcome("compose", compose_out, _stage_cost(compose_out, "compose")),
    )
    return WorkflowRun(
        revision=getattr(client, "revision", None), parent=parent, stages=stages
    )


def full_config_from_harness2(
    parent: CandidateVersion, composed_config: Mapping[str, Any]
) -> CandidateVersion:
    """Restore the composed output to the full config and prove lossless re-import.

    A04: export → re-import keeps the identical complete-config hash.  Missing
    parent settings are rejected; the diff is validated by the candidate
    contract (protected/non-searchable fields refused); the whole config passes
    the harness validation envelope.
    """

    if not isinstance(composed_config, Mapping):
        raise Harness2BridgeError("composed config must be a mapping")
    base = parent.to_payload()
    missing = sorted(key for key in base if key not in composed_config)
    if missing:
        raise Harness2BridgeError(f"composed config is missing settings: {missing}")
    diff = {
        key: value
        for key, value in composed_config.items()
        if key not in base or base[key] != value
    }
    proposal = CandidateProposal(
        optimizer_source="harness2",
        parent_hash=parent.hash,
        changed_fields=tuple(diff),
        config_diff=dict(diff),
    )
    version = compose_candidate(parent, proposal)
    HarnessConfig(parent_hash=version.parent_hash, config=version.to_payload())
    exported = export_candidate_config(version)
    reimported = import_candidate_config(exported, expected_hash=version.hash)
    if reimported.hash != version.hash:  # defensive; import_candidate_config checks
        raise Harness2BridgeError("harness2 full config re-import mismatch")
    return version


def independent_confirmation(
    evaluator: Any,
    *,
    baseline: ExecutionResult,
    candidate: ExecutionResult,
    policy: Any,
    stage_costs: Mapping[str, CostBreakdown | None],
) -> Confirmation:
    """Re-evaluate the composed full config under a fresh evaluation ID (A09).

    An unaccounted probe cost (missing, or a CostBreakdown with unknown
    categories) holds the confirmation before evaluation: the candidate can
    never promote on reused or unmeasured probe spend.
    """

    evaluation_id = uuid.uuid4().hex
    probe_cost = stage_costs.get("probe")
    if probe_cost is None or probe_cost.has_unknown():
        return Confirmation(
            evaluation_id=evaluation_id,
            gate_status="INCONCLUSIVE",
            reasons=("unaccounted_probe_cost",),
        )
    report = evaluator.evaluate(baseline, candidate, policy)
    return Confirmation(
        evaluation_id=evaluation_id,
        gate_status=report.gate_status,
        reasons=tuple(report.reasons),
        report=report,
    )


def promote_confirmed(
    confirmation: Confirmation,
    *,
    candidate_hash: str,
    promote: Callable[[str, str, int], Any],
    expected_generation: int,
) -> PromotionDecision:
    """Promote only on a passing gate; the injected port enforces generation CAS.

    A CAS mismatch raised by the port propagates (never swallowed, never
    retried against another generation).
    """

    if confirmation.gate_status != "PASS":
        reasons = ",".join(confirmation.reasons) or "gate_not_pass"
        return PromotionDecision(promoted=False, reason=f"gate_not_pass:{reasons}")
    promote(candidate_hash, candidate_hash, expected_generation)
    return PromotionDecision(promoted=True, reason="confirmed")
