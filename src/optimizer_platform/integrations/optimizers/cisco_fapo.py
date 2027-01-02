"""Cisco FAPO optimizer contract adapter (real CLI NOT_RUN).

F15 (Issue #29): output and evaluate the whole chain with Cisco FAPO.
Real SDK/CLI execution is NOT_RUN/BLOCKED — the catalog
(``catalog/oss_adapters.yaml``) records cisco-fapo at I0
(OFFICIAL_CONTRACT_REVIEWED_NOT_IMPLEMENTED): the install is a GitHub-source
editable install (``python -m pip install -e .``, not executed; not PyPI) and
tenant configuration, API credentials, chain dataset, and fixed-version
offline contract run remain unresolved.  The real CLI is not cloned or
executed without controller approval.

The bridge below is SDK-, DB- and integration-independent: the chain client
and evaluator are injected and only platform contracts are used.  It drives
multi-stage chain candidates through the injected boundary, composes them
into a full config (stage order preserved), proves lossless re-import (A04:
export/re-import identical hash + stage order match), re-evaluates the final
chain config under a fresh evaluation ID with all stage costs included (A09,
F02 convention), and promotes only on a passing gate plus generation CAS
(R06).  Stage costs stay separated per stage (F02/F05/F12/F14 convention);
an unaccounted stage cost holds the confirmation so the candidate can never
promote.  Credential contamination is refused at the redaction boundary:
secret-key detection reuses the telemetry sink's ``_SECRET_KEY_PARTS``
convention, refusal messages name key paths only (never secret values), and
evidence assembly redacts values at the same boundary.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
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
from optimizer_platform.contracts.execution import CostBreakdown, ExecutionResult
from optimizer_platform.integrations.optimizers.client import ClientOptimizer

# Credential detection reuses the telemetry redaction boundary convention
# (single source of truth; opik.py imports the opik SDK lazily, so this
# import never pulls in a third-party SDK).
from optimizer_platform.integrations.telemetry.opik import _SECRET_KEY_PARTS
from optimizer_platform.modules.optimization.domain import compose_candidate


class CiscoFAPOOptimizer(ClientOptimizer):
    source = "cisco_fapo"


# --------------------------------------------------------------------------
# real SDK status (honest record; skip != PASS)
# --------------------------------------------------------------------------

REAL_SDK_STATUS = "NOT_RUN"
REAL_SDK_REVISION = "2b00a751d278b4a7e770ffdd1af9a0e6597dc29c"
REAL_SDK_INSTALL_COMMAND = "python -m pip install -e . (not executed)"
REAL_SDK_REASON = (
    "cisco-fapo install is a GitHub-source editable install (not executed; "
    "not PyPI) and tenant configuration, API credentials, chain dataset, and "
    "fixed-version offline contract run are unresolved "
    "(catalog/oss_adapters.yaml I0 blocker); real CLI execution requires "
    "controller approval"
)


class CiscoFAPOBridgeError(ValueError):
    """A FAPO chain output cannot be restored and re-evaluated."""


# --------------------------------------------------------------------------
# bridge value objects
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class ChainStage:
    """One ordered chain stage: config changes plus its accounted cost."""

    name: str
    changes: Mapping[str, Any]
    cost: CostBreakdown | None = None


@dataclass(frozen=True)
class ChainRun:
    """Multi-stage chain optimization run through the injected client."""

    revision: str | None
    parent: CandidateVersion
    stages: tuple[ChainStage, ...]

    @property
    def stage_costs(self) -> dict[str, CostBreakdown | None]:
        return {stage.name: stage.cost for stage in self.stages}

    @property
    def stage_order(self) -> tuple[str, ...]:
        return tuple(stage.name for stage in self.stages)


@dataclass(frozen=True)
class ChainCandidate:
    """Exported whole chain: ordered stages + full config (A04 lossless)."""

    stages: tuple[ChainStage, ...]
    config: CandidateVersion
    chain_digest: str

    @property
    def hash(self) -> str:
        """The full-config identity (A04 hash)."""

        return self.config.hash

    def to_payload(self) -> dict[str, Any]:
        return self.config.to_payload()


@dataclass(frozen=True)
class ChainEvaluation:
    """Independent re-evaluation of the full chain config under a fresh ID."""

    evaluation_id: str
    gate_status: str
    reasons: tuple[str, ...] = ()
    stage_cost_totals: dict[str, int | None] = field(default_factory=dict)
    total_stage_cost: int | None = None
    report: EvaluationReport | None = None


@dataclass(frozen=True)
class PromotionDecision:
    promoted: bool
    reason: str


# --------------------------------------------------------------------------
# redaction boundary (reuses the telemetry _SECRET_KEY_PARTS convention)
# --------------------------------------------------------------------------


def _secret_key_hit(key: str) -> bool:
    lowered = key.lower()
    return any(part in lowered for part in _SECRET_KEY_PARTS)


def _secret_key_paths(value: Any, path: str = "") -> list[str]:
    """Find credential-key paths in a chain output (paths only, never values)."""

    hits: list[str] = []
    if isinstance(value, Mapping):
        for key, item in value.items():
            name = str(key)
            here = f"{path}.{name}" if path else name
            if _secret_key_hit(name):
                hits.append(here)
            hits.extend(_secret_key_paths(item, here))
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            hits.extend(_secret_key_paths(item, f"{path}[{index}]"))
    return hits


def redact_secrets(value: Any, key: str = "") -> Any:
    """Redact credential values at the same boundary as the telemetry sink."""

    if _secret_key_hit(key):
        return "[REDACTED]"
    if isinstance(value, Mapping):
        return {str(k): redact_secrets(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_secrets(item) for item in value]
    return value


# --------------------------------------------------------------------------
# bridge functions (pure; client/evaluator/promote are injected)
# --------------------------------------------------------------------------


def _as_mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise CiscoFAPOBridgeError(f"{label} must be a mapping")
    return value


def _optional_cost(value: Any, label: str) -> CostBreakdown | None:
    if value is None:
        return None  # unaccounted
    if not isinstance(value, CostBreakdown):
        raise CiscoFAPOBridgeError(f"{label} cost must be a CostBreakdown or None")
    return value


def run_chain_optimization(
    client: Any, parent: CandidateVersion, context: dict[str, Any]
) -> ChainRun:
    """Drive the injected client's whole-chain optimization workflow.

    Refuses protected context before any client call; validates the chain
    output shape (plan coverage: missing/extra/out-of-order stages refused);
    refuses partial-candidate score reuse (scores without config changes) —
    A09 requires the final config to be re-evaluated, never upstream scores;
    and refuses credential contamination at the redaction boundary (key
    paths only in the refusal message, never the secret value).
    """

    if not isinstance(context, dict):
        raise TypeError("context must be a dict")
    protected = PROTECTED_FIELDS & set(context)
    if protected:
        raise ValueError(
            f"optimizer context contains protected fields: {sorted(protected)}"
        )
    if not isinstance(parent, CandidateVersion):
        raise TypeError("parent must be a CandidateVersion")
    if not callable(getattr(client, "propose_chain", None)):
        raise CiscoFAPOBridgeError(
            "cisco_fapo client must provide a callable propose_chain method"
        )
    output = _as_mapping(
        client.propose_chain(parent, dict(context)), "propose_chain output"
    )

    # credential scan on the whole output: key paths only, never values
    credential_hits = _secret_key_paths(output)
    if credential_hits:
        raise CiscoFAPOBridgeError(
            f"chain output contains credential keys: {credential_hits}"
        )

    stages_out = output.get("stages")
    if not isinstance(stages_out, (list, tuple)) or not stages_out:
        if {"scores", "score"} & set(output):
            raise CiscoFAPOBridgeError(
                "partial candidate score reuse: chain output must contain stage "
                "configs, not scores only"
            )
        raise CiscoFAPOBridgeError("chain output must contain a non-empty stages list")

    stages: list[ChainStage] = []
    for index, item in enumerate(stages_out):
        stage_out = _as_mapping(item, f"chain stage {index}")
        name = stage_out.get("name")
        if not isinstance(name, str) or not name:
            raise CiscoFAPOBridgeError("chain stages require a non-empty name")
        changes = stage_out.get("changes")
        if changes is None and ({"scores", "score"} & set(stage_out)):
            raise CiscoFAPOBridgeError(
                "partial candidate score reuse: chain stages must carry config "
                "changes, not scores only"
            )
        stages.append(
            ChainStage(
                name=name,
                changes=dict(_as_mapping(changes, f"stage {name} changes")),
                cost=_optional_cost(stage_out.get("cost"), name),
            )
        )

    plan = output.get("plan")
    if (
        not isinstance(plan, (list, tuple))
        or not plan
        or any(not isinstance(name, str) or not name for name in plan)
    ):
        raise CiscoFAPOBridgeError(
            "chain output must declare a non-empty plan of stage names"
        )
    if len(set(plan)) != len(plan):
        raise CiscoFAPOBridgeError("declared plan must not contain duplicate stages")
    names = [stage.name for stage in stages]
    if len(set(names)) != len(names):
        raise CiscoFAPOBridgeError("chain output must not contain duplicate stages")
    missing = [name for name in plan if name not in names]
    if missing:
        raise CiscoFAPOBridgeError(f"chain is missing declared stages: {missing}")
    extra = [name for name in names if name not in plan]
    if extra:
        raise CiscoFAPOBridgeError(
            f"chain has stages outside the declared plan: {extra}"
        )
    if tuple(names) != tuple(plan):
        raise CiscoFAPOBridgeError("chain stage order does not match the declared plan")

    return ChainRun(
        revision=getattr(client, "revision", None), parent=parent, stages=tuple(stages)
    )


def full_config_from_chain(parent: CandidateVersion, run: ChainRun) -> ChainCandidate:
    """Compose the ordered chain stages into the full config and prove A04.

    Stage changes are applied in chain order (later stages win on key
    collision); the whole diff is validated by the candidate contract
    (protected/non-searchable fields refused); export → re-import keeps the
    identical complete-config hash (A04).  The chain digest covers the stage
    order, per-stage change hashes and the full-config hash.
    """

    if not isinstance(run, ChainRun):
        raise TypeError("run must be a ChainRun")
    diff: dict[str, Any] = {}
    for stage in run.stages:
        credential_hits = _secret_key_paths(stage.changes)
        if credential_hits:  # defensive; run_chain_optimization already scanned
            raise CiscoFAPOBridgeError(
                f"stage {stage.name} contains credential keys: {credential_hits}"
            )
        diff.update(stage.changes)
    proposal = CandidateProposal(
        optimizer_source="cisco_fapo",
        parent_hash=parent.hash,
        changed_fields=tuple(diff),
        config_diff=dict(diff),
    )
    version = compose_candidate(parent, proposal)
    exported = export_candidate_config(version)
    reimported = import_candidate_config(exported, expected_hash=version.hash)
    if reimported.hash != version.hash:  # defensive; import_candidate_config checks
        raise CiscoFAPOBridgeError("fapo full config re-import mismatch")
    chain_digest = canonical_hash(
        {
            "stage_order": [stage.name for stage in run.stages],
            "stage_change_hashes": [
                canonical_hash(stage.changes) for stage in run.stages
            ],
            "config_hash": version.hash,
        }
    )
    return ChainCandidate(stages=run.stages, config=version, chain_digest=chain_digest)


def export_chain(candidate: ChainCandidate) -> dict[str, Any]:
    """Export the whole chain as an ordered, machine-readable record.

    The record keeps the stage order and per-stage change hashes plus the
    full-config payload/hash and chain digest for evidence (C05/C10).
    """

    if not isinstance(candidate, ChainCandidate):
        raise TypeError("candidate must be a ChainCandidate")
    return {
        "stages": [
            {
                "name": stage.name,
                "changes": dict(stage.changes),
                "change_hash": canonical_hash(stage.changes),
            }
            for stage in candidate.stages
        ],
        "config": candidate.config.to_payload(),
        "config_hash": candidate.config.hash,
        "chain_digest": candidate.chain_digest,
    }


def import_chain(payload: Mapping[str, Any], *, expected_stage_order: Sequence[str]):
    """Re-acquire an exported chain record; refuse order drift and hash mismatch.

    A04 + order match: the re-imported full config must carry the identical
    complete-config hash, and the stage order must match the expected order.
    """

    record = _as_mapping(payload, "chain record")
    stages_out = record.get("stages")
    if not isinstance(stages_out, (list, tuple)) or not stages_out:
        raise CiscoFAPOBridgeError("chain record must contain a non-empty stages list")
    names: list[str] = []
    stages: list[ChainStage] = []
    change_hashes: list[str] = []
    for index, item in enumerate(stages_out):
        stage_out = _as_mapping(item, f"chain record stage {index}")
        name = stage_out.get("name")
        if not isinstance(name, str) or not name:
            raise CiscoFAPOBridgeError("chain record stages require a non-empty name")
        changes = dict(_as_mapping(stage_out.get("changes"), f"stage {name} changes"))
        names.append(name)
        change_hashes.append(canonical_hash(changes))
        stages.append(ChainStage(name=name, changes=changes))
    if tuple(names) != tuple(expected_stage_order):
        raise CiscoFAPOBridgeError("chain stage order drift on re-import")
    config_payload = record.get("config")
    if not isinstance(config_payload, Mapping):
        raise CiscoFAPOBridgeError("chain record config must be a mapping")
    config_hash = record.get("config_hash")
    if not isinstance(config_hash, str) or not config_hash:
        raise CiscoFAPOBridgeError("chain record requires a config_hash")
    try:
        version = import_candidate_config(config_payload, expected_hash=config_hash)
    except ValueError as exc:
        raise CiscoFAPOBridgeError(
            f"chain full config hash mismatch on re-import: {exc}"
        ) from exc
    chain_digest = canonical_hash(
        {
            "stage_order": names,
            "stage_change_hashes": change_hashes,
            "config_hash": config_hash,
        }
    )
    declared_digest = record.get("chain_digest")
    if declared_digest != chain_digest:
        raise CiscoFAPOBridgeError("chain digest mismatch on re-import")
    return ChainCandidate(
        stages=tuple(stages), config=version, chain_digest=chain_digest
    )


def independent_chain_evaluation(
    evaluator: Any,
    *,
    baseline: ExecutionResult,
    candidate: ExecutionResult,
    policy: Any,
    stage_costs: Mapping[str, CostBreakdown | None],
) -> ChainEvaluation:
    """Re-evaluate the full chain config under a fresh evaluation ID (A09).

    All stage costs are included: per-stage totals stay separated and the
    overall total sums them.  An unaccounted stage cost (missing, or a
    CostBreakdown with unknown categories) holds the confirmation before
    evaluation: the candidate can never promote on unmeasured stage spend.
    """

    if not isinstance(baseline, ExecutionResult) or not isinstance(
        candidate, ExecutionResult
    ):
        raise TypeError("baseline and candidate must be ExecutionResult")
    if not callable(getattr(evaluator, "evaluate", None)):
        raise CiscoFAPOBridgeError("evaluator must provide a callable evaluate method")
    evaluation_id = uuid.uuid4().hex
    stage_cost_totals: dict[str, int | None] = {}
    for name, cost in stage_costs.items():
        stage_cost_totals[name] = (
            cost.total() if (cost is not None and not cost.has_unknown()) else None
        )
    # explicit per-item check keeps the sum type-safe (dict values do not
    # narrow through any()); an unaccounted stage holds the confirmation
    total: int | None = None
    if stage_cost_totals:
        total = 0
        for value in stage_cost_totals.values():
            if value is None:
                total = None
                break
            total += value
    if total is None:
        return ChainEvaluation(
            evaluation_id=evaluation_id,
            gate_status="INCONCLUSIVE",
            reasons=("unaccounted_stage_cost",),
            stage_cost_totals=stage_cost_totals,
            total_stage_cost=None,
        )
    report = evaluator.evaluate(baseline, candidate, policy)
    return ChainEvaluation(
        evaluation_id=evaluation_id,
        gate_status=report.gate_status,
        reasons=tuple(report.reasons),
        stage_cost_totals=stage_cost_totals,
        total_stage_cost=total,
        report=report,
    )


def promote_confirmed(
    confirmation: ChainEvaluation,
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
