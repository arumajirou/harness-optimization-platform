"""Independent Agent Lightning training contract behind an injected client.

This adapter is disabled by default and is not connected to candidate promotion.
The fake-client tests do not establish a real Agent Lightning connection.

F16 (Issue #30) adds a training/checkpoint-recovery bridge below: a fake job
drives rollout -> small-scale training -> checkpoint registration -> boundary
interrupt -> resume (recovery) through the injected client, records training
and inference on separate budgets (F05 reserve/settle path), refuses
corrupt checkpoints (digest mismatch keeps the parent version), refuses
duplicate job resubmission (idempotent for identical content), re-evaluates
under a fresh evaluation ID (F02 convention), and keeps promotion
unconnected: an external training-completion notice never carries promotion
authority (FOLLOWUP_DDD).  Real training stays NOT_RUN/BLOCKED (G3 GPU gate,
dataset permission and resource ceiling are unmet; catalog install_command is
null), so only fake-job evidence is produced here.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from optimizer_platform.contracts.candidate import canonical_hash
from optimizer_platform.contracts.capabilities import AdapterCapabilities
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.execution import CostBreakdown, ExecutionResult
from optimizer_platform.contracts.training import TrainingRequest, TrainingResult


class AgentLightningTraining:
    """Start training only through the explicit, independent training port."""

    def __init__(self, client: Any, *, enabled: bool = False) -> None:
        if not isinstance(enabled, bool):
            raise TypeError("enabled must be boolean")
        self._client = client
        self._enabled = enabled

    def capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities()

    def start(self, request: TrainingRequest) -> TrainingResult:
        if not self._enabled:
            return TrainingResult(status="NOT_RUN", reason="disabled")
        try:
            result = self._client.train(request)
        except Exception as exc:  # noqa: BLE001
            # Do not propagate client messages that may contain secrets.
            return TrainingResult(status="FAILED", reason=type(exc).__name__)
        if not isinstance(result, TrainingResult):
            raise TypeError("training client must return TrainingResult")
        return result


# --------------------------------------------------------------------------
# real SDK status (honest record; skip != PASS)
# --------------------------------------------------------------------------

REAL_SDK_STATUS = "NOT_RUN"
REAL_SDK_REVISION = "3c7741de4d2e5cc67878c28ac2b1f9729bd2b739"
REAL_SDK_INSTALL_COMMAND: str | None = None  # catalog install_command: null
REAL_TRAINING_GATES: tuple[str, ...] = (
    "G3",
    "dataset-permission",
    "resource-ceiling",
    "live-training-authorization",
)
REAL_SDK_REASON = (
    "agent-lightning install path is undetermined (catalog install_command: null) "
    "and real training requires the G3 GPU gate plus dataset permission and a "
    "resource ceiling, none of which are authorized; only fake-job evidence "
    "is produced here (skip != PASS)"
)


class AgentLightningBridgeError(ValueError):
    """A training/checkpoint artifact cannot be recovered or adopted."""


# --------------------------------------------------------------------------
# bridge value objects
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class RolloutBatch:
    """Rollout output pinned by digest over the allowed dataset reference."""

    dataset_ref: str
    digest: str
    record_count: int
    inference_cost: CostBreakdown


@dataclass(frozen=True)
class CheckpointRecord:
    """One registered checkpoint: digest-verified against its payload."""

    checkpoint_id: str
    step: int
    digest: str
    model_digest: str
    learning_cost: CostBreakdown


@dataclass(frozen=True)
class TrainingJob:
    """A training job tracked through the bridge (immutable state transitions)."""

    job_id: str
    revision: str | None
    status: str  # RUNNING | INTERRUPTED | SUCCEEDED | FAILED
    request_digest: str
    rollout: RolloutBatch | None = None
    checkpoints: tuple[CheckpointRecord, ...] = ()

    def __post_init__(self) -> None:
        if self.status not in {"RUNNING", "INTERRUPTED", "SUCCEEDED", "FAILED"}:
            raise ValueError(f"invalid training job status: {self.status}")

    @property
    def last_checkpoint(self) -> CheckpointRecord | None:
        return self.checkpoints[-1] if self.checkpoints else None


@dataclass(frozen=True)
class PhaseReservations:
    """Separate budget reservations for the learning and inference phases."""

    learning_reservation_id: str
    inference_reservation_id: str


@dataclass(frozen=True)
class RecoveryEvidence:
    """State observed after resuming an interrupted job from its checkpoint."""

    job_id: str
    checkpoint_ref: str
    resumed_from_step: int
    remaining_budget_micro_usd: int


@dataclass(frozen=True)
class IndependentEvaluationOutcome:
    """Independent re-evaluation under a fresh evaluation ID (F02 convention)."""

    evaluation_id: str
    gate_status: str
    artifact_digests: Mapping[str, str]
    report: EvaluationReport | None = None


@dataclass(frozen=True)
class TrainingCompletionNotice:
    """External completion notice: evidence only, never promotion authority."""

    job_id: str
    status: str
    promotion_authority: bool = False


@dataclass(frozen=True)
class AdoptionDecision:
    adopted: bool
    reasons: tuple[str, ...] = ()


class JobRegistry:
    """In-memory job-id registry for duplicate-job prevention (pure, no SDK/DB)."""

    def __init__(self) -> None:
        self._jobs: dict[str, tuple[str, TrainingJob]] = {}

    def get(self, job_id: str) -> tuple[str, TrainingJob] | None:
        return self._jobs.get(job_id)

    def put(self, job_id: str, request_digest: str, job: TrainingJob) -> None:
        self._jobs[job_id] = (request_digest, job)


# --------------------------------------------------------------------------
# bridge functions (pure; client/accounting/evaluator are injected)
# --------------------------------------------------------------------------


def _request_digest(request: TrainingRequest) -> str:
    return canonical_hash(
        {
            "candidate_hash": request.candidate_hash,
            "dataset_ref": request.dataset_ref,
            "parameters": dict(request.parameters),
        }
    )


def start_job(
    client: Any, registry: JobRegistry, job_id: str, request: TrainingRequest
) -> tuple[TrainingJob, str]:
    """Start (or idempotently reuse) a training job; refuse duplicate resubmission.

    Same job id with identical request content is idempotent (the client is
    not called again); the same job id with different content is refused.
    """

    if not isinstance(job_id, str) or not job_id:
        raise ValueError("job_id is required")
    digest = _request_digest(request)
    existing = registry.get(job_id)
    if existing is not None:
        existing_digest, job = existing
        if existing_digest == digest:
            return job, "idempotent"
        raise AgentLightningBridgeError(
            f"duplicate job id with different content: {job_id}"
        )
    output = client.train(request, job_id)
    if not isinstance(output, Mapping):
        raise AgentLightningBridgeError("train output must be a mapping")
    if output.get("job_id") != job_id:
        raise AgentLightningBridgeError("train output job_id does not match")
    job = TrainingJob(
        job_id=job_id,
        revision=getattr(client, "revision", None),
        status="RUNNING",
        request_digest=digest,
    )
    registry.put(job_id, digest, job)
    return job, "new"


def run_rollout(
    client: Any,
    request: TrainingRequest,
    *,
    allowed_dataset_refs: Sequence[str],
    inference_cost: CostBreakdown,
) -> RolloutBatch:
    """Run the rollout phase; refuse datasets outside the allowed references."""

    if request.dataset_ref not in tuple(allowed_dataset_refs):
        raise AgentLightningBridgeError(
            "dataset_ref is not in the allowed dataset references"
        )
    if not isinstance(inference_cost, CostBreakdown):
        raise TypeError("inference_cost must be a CostBreakdown")
    output = client.rollout(request)
    if not isinstance(output, Mapping):
        raise AgentLightningBridgeError("rollout output must be a mapping")
    if output.get("dataset_ref") != request.dataset_ref:
        raise AgentLightningBridgeError("rollout dataset_ref does not match request")
    records = output.get("records")
    if not isinstance(records, (list, tuple)):
        raise AgentLightningBridgeError("rollout records must be a list")
    record_count = output.get("record_count")
    if isinstance(record_count, bool) or not isinstance(record_count, int):
        raise AgentLightningBridgeError("rollout record_count must be an integer")
    digest = canonical_hash(
        {"dataset_ref": request.dataset_ref, "records": [dict(r) for r in records]}
    )
    return RolloutBatch(
        dataset_ref=request.dataset_ref,
        digest=digest,
        record_count=record_count,
        inference_cost=inference_cost,
    )


def reserve_phase_budgets(
    accounting: Any,
    experiment_id: str,
    *,
    learning_limit: int,
    inference_limit: int,
) -> PhaseReservations:
    """Reserve the learning and inference phases on separate budgets (F05 path)."""

    for label, amount in (
        ("learning_limit", learning_limit),
        ("inference_limit", inference_limit),
    ):
        if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
            raise ValueError(f"{label} must be a positive integer")
    learning_reservation_id = accounting.reserve(experiment_id, learning_limit)
    inference_reservation_id = accounting.reserve(experiment_id, inference_limit)
    return PhaseReservations(
        learning_reservation_id=learning_reservation_id,
        inference_reservation_id=inference_reservation_id,
    )


def settle_phase_budgets(
    accounting: Any,
    reservations: PhaseReservations,
    *,
    learning_actual: int,
    inference_actual: int,
) -> None:
    """Settle each phase reservation exactly once with its measured actual."""

    if not isinstance(reservations, PhaseReservations):
        raise TypeError("reservations must be a PhaseReservations")
    for label, reservation_id, actual in (
        ("learning", reservations.learning_reservation_id, learning_actual),
        ("inference", reservations.inference_reservation_id, inference_actual),
    ):
        if isinstance(actual, bool) or not isinstance(actual, int) or actual < 0:
            raise ValueError(f"{label}_actual must be a non-negative integer")
    accounting.settle(reservations.learning_reservation_id, learning_actual)
    accounting.settle(reservations.inference_reservation_id, inference_actual)


def register_checkpoint(
    client: Any, job: TrainingJob, *, step: int, learning_cost: CostBreakdown
) -> TrainingJob:
    """Register a checkpoint after digest-verifying its payload.

    A digest mismatch (corrupt checkpoint) is refused and the job — including
    its parent checkpoint versions — is left unchanged.
    """

    if not isinstance(job, TrainingJob):
        raise TypeError("job must be a TrainingJob")
    if isinstance(step, bool) or not isinstance(step, int) or step <= 0:
        raise ValueError("step must be a positive integer")
    if not isinstance(learning_cost, CostBreakdown):
        raise TypeError("learning_cost must be a CostBreakdown")
    output = client.checkpoint(job.job_id, step)
    if not isinstance(output, Mapping):
        raise AgentLightningBridgeError("checkpoint output must be a mapping")
    payload = output.get("payload")
    declared = output.get("digest")
    if not isinstance(payload, Mapping):
        raise AgentLightningBridgeError("checkpoint payload must be a mapping")
    if not isinstance(declared, str) or not declared:
        raise AgentLightningBridgeError("checkpoint digest is required")
    recomputed = canonical_hash(dict(payload))
    if recomputed != declared:
        raise AgentLightningBridgeError(
            f"checkpoint digest mismatch at step {step}; parent kept"
        )
    record = CheckpointRecord(
        checkpoint_id=f"{job.job_id}-ckpt-{step}",
        step=step,
        digest=recomputed,
        model_digest=canonical_hash({"model": str(payload.get("model"))}),
        learning_cost=learning_cost,
    )
    return replace(job, checkpoints=job.checkpoints + (record,))


def interrupt_at_boundary(job: TrainingJob) -> TrainingJob:
    """Mark the job interrupted at a phase boundary (state transition only)."""

    if not isinstance(job, TrainingJob):
        raise TypeError("job must be a TrainingJob")
    if job.status != "RUNNING":
        raise AgentLightningBridgeError("only a running job can be interrupted")
    return replace(job, status="INTERRUPTED")


def resume_job(
    client: Any, job: TrainingJob, *, accounting: Any, experiment_id: str
) -> RecoveryEvidence:
    """Resume an interrupted job from its last registered checkpoint.

    Recovery requires a registered checkpoint and evidence of the remaining
    budget after the resume; without a checkpoint there is nothing to recover
    from and the job is not adopted.
    """

    if not isinstance(job, TrainingJob):
        raise TypeError("job must be a TrainingJob")
    if job.status != "INTERRUPTED":
        raise AgentLightningBridgeError("only an interrupted job can be resumed")
    checkpoint = job.last_checkpoint
    if checkpoint is None:
        raise AgentLightningBridgeError(
            "no registered checkpoint; interrupted job cannot be recovered"
        )
    output = client.resume(job.job_id, checkpoint.checkpoint_id)
    if not isinstance(output, Mapping):
        raise AgentLightningBridgeError("resume output must be a mapping")
    if (
        output.get("job_id") != job.job_id
        or output.get("resumed_from") != checkpoint.checkpoint_id
    ):
        raise AgentLightningBridgeError("resume output does not match the checkpoint")
    snapshot = accounting.snapshot(experiment_id)
    remaining = (
        int(snapshot["limit_micro_usd"])
        - int(snapshot["settled_total"])
        - int(snapshot["open_total"])
    )
    return RecoveryEvidence(
        job_id=job.job_id,
        checkpoint_ref=checkpoint.checkpoint_id,
        resumed_from_step=checkpoint.step,
        remaining_budget_micro_usd=remaining,
    )


def adoption_decision(
    job: TrainingJob, *, budget_ok: bool, gate_status: str
) -> AdoptionDecision:
    """Decide adoption explicitly; a missing checkpoint or budget never adopts."""

    if not isinstance(job, TrainingJob):
        raise TypeError("job must be a TrainingJob")
    reasons: list[str] = []
    if job.last_checkpoint is None:
        reasons.append("no_registered_checkpoint")
    if not budget_ok:
        reasons.append("budget_shortage")
    if gate_status != "PASS":
        reasons.append("gate_not_passed")
    return AdoptionDecision(adopted=not reasons, reasons=tuple(reasons))


def independent_evaluation(
    evaluator: Any,
    *,
    job: TrainingJob,
    baseline: ExecutionResult,
    candidate: ExecutionResult,
    policy: Any,
) -> IndependentEvaluationOutcome:
    """Re-evaluate the trained job under a fresh evaluation ID (F02 convention).

    The artifact digests (rollout output, checkpoint, model artifact) are
    recorded with the outcome so reproduction stays checkable.
    """

    if not isinstance(job, TrainingJob):
        raise TypeError("job must be a TrainingJob")
    if job.rollout is None or job.last_checkpoint is None:
        raise AgentLightningBridgeError(
            "independent evaluation requires rollout and checkpoint digests"
        )
    evaluation_id = uuid.uuid4().hex
    report = evaluator.evaluate(baseline, candidate, policy)
    return IndependentEvaluationOutcome(
        evaluation_id=evaluation_id,
        gate_status=report.gate_status,
        artifact_digests={
            "rollout_output": job.rollout.digest,
            "checkpoint": job.last_checkpoint.digest,
            "model_artifact": job.last_checkpoint.model_digest,
        },
        report=report,
    )


def notify_training_completion(
    job: TrainingJob, *, promote: Any = None
) -> TrainingCompletionNotice:
    """Record an external training-completion notice without promotion authority.

    FOLLOWUP_DDD: an external score or learning-completion notice never
    promotes.  A ``promote`` port may be supplied for wiring checks but is
    never invoked on this path; promotion stays unconnected.
    """

    if not isinstance(job, TrainingJob):
        raise TypeError("job must be a TrainingJob")
    # Intentionally no promote(...) call: promotion authority never crosses
    # this boundary (the injected port, if any, is only a tripwire).
    del promote
    return TrainingCompletionNotice(
        job_id=job.job_id, status=job.status, promotion_authority=False
    )
