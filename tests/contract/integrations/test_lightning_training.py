"""F16 (Issue #30): Agent Lightning training/checkpoint-recovery bridge contract tests.

Evidence categories are labeled per test (FOLLOWUP_TDD F16 counterexample
rule — offline and real-SDK evidence must stay separated):

- ``offline (fake)``: system python, an injected fake Agent Lightning client
  and synthetic rollout/checkpoint fixtures; no real Agent Lightning SDK,
  GPU, verl/vLLM runtime, or live training is imported or executed.  The
  bridge drives rollout -> small-scale training -> checkpoint registration
  -> boundary interrupt -> resume (recovery) through the injected boundary,
  records training and inference on separate budgets (F05 reserve/settle),
  reproduces under a fresh independent evaluation ID (F02 convention), and
  keeps promotion unconnected: an external training-completion notice never
  grants promotion authority (FOLLOWUP_DDD).
- ``real-SDK``: NOT_RUN/BLOCKED.  The catalog (``oss_adapters.yaml``) records
  agent-lightning at I1 FAKE_UPSTREAM_CONTRACT_IMPLEMENTED_OFFLINE (F17 stage
  promotion from I0; history retained in ``stage_history``) with
  ``install_command: null`` (the official install path is undetermined) and
  real training requires the G3 GPU gate plus dataset permission and a
  resource ceiling, none of which are authorized.  skip != PASS; the real
  side of O06/C03 stays honestly unmet.

Per-product C-condition mapping for the offline side lives in
var/runs/acceptance-followup-20261228/f16-report.md.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml

from optimizer_platform.contracts.candidate import canonical_hash
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.execution import (
    NOT_APPLICABLE,
    CostBreakdown,
    ExecutionResult,
)
from optimizer_platform.contracts.training import TrainingRequest
from optimizer_platform.integrations.training.agent_lightning import (
    REAL_SDK_INSTALL_COMMAND,
    REAL_SDK_REASON,
    REAL_SDK_REVISION,
    REAL_SDK_STATUS,
    REAL_TRAINING_GATES,
    AgentLightningBridgeError,
    IndependentEvaluationOutcome,
    JobRegistry,
    RecoveryEvidence,
    TrainingCompletionNotice,
    TrainingJob,
    adoption_decision,
    independent_evaluation,
    interrupt_at_boundary,
    notify_training_completion,
    register_checkpoint,
    reserve_phase_budgets,
    resume_job,
    run_rollout,
    settle_phase_budgets,
    start_job,
)
from optimizer_platform.modules.experiments.domain import Budget, BudgetError

CATALOG_PATH = Path(__file__).resolve().parents[3] / "catalog" / "oss_adapters.yaml"

# Fixed-version pin recorded in catalog/oss_adapters.yaml (revision field).
PINNED_REVISION = "3c7741de4d2e5cc67878c28ac2b1f9729bd2b739"

JOB_ID = "job-f16-1"
EXP_ID = "exp-f16"
CANDIDATE_HASH = "c" * 64
DATASET_REF = "fixture://lightning-rollout-v1"
ALLOWED_REFS: tuple[str, ...] = (DATASET_REF,)

# Budget ceilings (micro-USD).  Learning and inference are reserved and
# settled on separate reservations (F05 path); the limit covers both.
LIMIT = 10_000
LEARNING_LIMIT = 5_000
INFERENCE_LIMIT = 3_000
LEARNING_ACTUAL_PER_STEP = 1_200
INFERENCE_ACTUAL = 1_800
CHECKPOINT_STEPS: tuple[int, ...] = (1, 2)


def _request(
    *, dataset_ref: str = DATASET_REF, candidate_hash: str = CANDIDATE_HASH
) -> TrainingRequest:
    return TrainingRequest(
        candidate_hash=candidate_hash,
        dataset_ref=dataset_ref,
        parameters={"objective": "quality", "steps": 2},
    )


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


def _inference_cost() -> CostBreakdown:
    return _cost(target_agent=INFERENCE_ACTUAL)


def _learning_cost() -> CostBreakdown:
    return _cost(local_compute=LEARNING_ACTUAL_PER_STEP)


# --------------------------------------------------------------------------
# evidence collection (F16_EVIDENCE_PATH; serial tests, atomic replace)
# --------------------------------------------------------------------------

_EVIDENCE_PATH = os.environ.get("F16_EVIDENCE_PATH")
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


class _FakeLightningClient:
    """Injected fake boundary for the Agent Lightning training client.

    Output shapes (duck-typed; the real SDK is NOT_RUN):
    ``rollout(request)`` -> ``{"dataset_ref", "records", "record_count"}``
    ``train(request, job_id)`` -> ``{"job_id", "status"}``
    ``checkpoint(job_id, step)`` -> ``{"payload", "digest"}``
    ``resume(job_id, from_checkpoint)`` -> ``{"job_id", "resumed_from", "status"}``
    """

    revision = PINNED_REVISION

    def __init__(self, *, corrupt_checkpoint: bool = False) -> None:
        self._corrupt = corrupt_checkpoint
        self.rollout_calls = 0
        self.train_calls = 0
        self.resume_calls: list[tuple[str, str]] = []

    def rollout(self, request: TrainingRequest) -> dict[str, Any]:
        self.rollout_calls += 1
        records = [{"index": i, "prompt_ref": f"rollout-{i}"} for i in range(3)]
        return {
            "dataset_ref": request.dataset_ref,
            "records": records,
            "record_count": len(records),
        }

    def train(self, request: TrainingRequest, job_id: str) -> dict[str, Any]:
        self.train_calls += 1
        return {"job_id": job_id, "status": "RUNNING"}

    def checkpoint(self, job_id: str, step: int) -> dict[str, Any]:
        payload = {"job_id": job_id, "step": step, "model": f"model-at-step-{step}"}
        digest = canonical_hash(payload)
        if self._corrupt:
            # Tamper with the payload but keep the original declared digest so
            # the bridge's recomputation mismatch rejects it (parent kept).
            payload = dict(payload)
            payload["model"] = "corrupted-model-artifact"
        return {"payload": payload, "digest": digest}

    def resume(self, job_id: str, from_checkpoint: str) -> dict[str, Any]:
        self.resume_calls.append((job_id, from_checkpoint))
        return {"job_id": job_id, "resumed_from": from_checkpoint, "status": "RUNNING"}


class _FakeEvaluator:
    """Injected evaluator port; counts calls and returns a fixed report."""

    def __init__(self, *, gate_status: str = "PASS", quality: float = 0.9) -> None:
        self.calls = 0
        self._gate_status = gate_status
        self._quality = quality

    def evaluate(
        self, baseline: ExecutionResult, candidate: ExecutionResult, policy: Any
    ) -> EvaluationReport:
        self.calls += 1
        return EvaluationReport(
            quality=self._quality,
            gate_status=self._gate_status,
            candidate_hash=candidate.config_hash,
        )


class _PromotionTripwire:
    """Promotion port that records any invocation; must never be called."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    def __call__(self, *args: Any) -> bool:
        self.calls.append(args)
        raise AssertionError("promotion must stay unconnected for F16")


# --------------------------------------------------------------------------
# pipeline helper (rollout -> train -> checkpoints -> interrupt -> resume)
# --------------------------------------------------------------------------


def _run_pipeline(
    *,
    corrupt: bool = False,
    steps: tuple[int, ...] = CHECKPOINT_STEPS,
    interrupt: bool = True,
    settle: bool = True,
):
    client = _FakeLightningClient(corrupt_checkpoint=corrupt)
    registry = JobRegistry()
    accounting = Budget(limit_micro_usd=LIMIT)
    request = _request()

    job, _outcome = start_job(client, registry, JOB_ID, request)
    rollout = run_rollout(
        client,
        request,
        allowed_dataset_refs=ALLOWED_REFS,
        inference_cost=_inference_cost(),
    )
    job = replace(job, rollout=rollout)  # attach the rollout batch to the job
    reservations = reserve_phase_budgets(
        accounting,
        EXP_ID,
        learning_limit=LEARNING_LIMIT,
        inference_limit=INFERENCE_LIMIT,
    )
    for step in steps:
        job = register_checkpoint(
            client, job, step=step, learning_cost=_learning_cost()
        )
    if settle:
        settle_phase_budgets(
            accounting,
            reservations,
            learning_actual=LEARNING_ACTUAL_PER_STEP * len(steps),
            inference_actual=INFERENCE_ACTUAL,
        )
    if interrupt:
        job = interrupt_at_boundary(job)
    evidence = resume_job(client, job, accounting=accounting, experiment_id=EXP_ID)
    return client, registry, accounting, job, rollout, evidence, reservations


# --------------------------------------------------------------------------
# main path: Given/When/Then (FOLLOWUP_TDD F16)
# --------------------------------------------------------------------------


def test_fake_job_recovers_from_registered_checkpoint_after_boundary_interrupt() -> (
    None
):
    # Given: a dedicated fake environment with a fixed-version client
    client, _registry, accounting, job, _rollout, evidence, _reservations = _run_pipeline()

    assert isinstance(job, TrainingJob)
    assert job.revision == PINNED_REVISION
    assert job.status == "INTERRUPTED"
    assert client.train_calls == 1
    assert client.rollout_calls == 1

    # When: the job is interrupted at the boundary and then resumed
    assert isinstance(evidence, RecoveryEvidence)
    assert evidence.job_id == JOB_ID
    assert evidence.checkpoint_ref == job.last_checkpoint.checkpoint_id  # type: ignore[union-attr]
    assert evidence.resumed_from_step == CHECKPOINT_STEPS[-1]
    assert client.resume_calls == [(JOB_ID, job.last_checkpoint.checkpoint_id)]  # type: ignore[union-attr]

    # Then: recovery is evidenced by job id + checkpoint ref + remaining budget
    settled = accounting.snapshot(EXP_ID)["settled_total"]
    assert (
        settled == LEARNING_ACTUAL_PER_STEP * len(CHECKPOINT_STEPS) + INFERENCE_ACTUAL
    )
    assert evidence.remaining_budget_micro_usd == LIMIT - settled
    _record(
        "main_path_recovery",
        {
            "job_id": evidence.job_id,
            "checkpoint_ref": evidence.checkpoint_ref,
            "resumed_from_step": evidence.resumed_from_step,
            "remaining_budget_micro_usd": evidence.remaining_budget_micro_usd,
            "settled_total": settled,
            "checkpoint_count": len(job.checkpoints),
        },
    )


def test_training_and_inference_costs_are_settled_on_separate_budgets() -> None:
    _client, _registry, accounting, job, rollout, _evidence, reservations = _run_pipeline()

    # Learning and inference are recorded on separate CostBreakdowns and
    # settled on separate reservations (F05 reserve/settle path).
    assert rollout.inference_cost.total() == INFERENCE_ACTUAL
    learning_total = sum(cp.learning_cost.total() for cp in job.checkpoints)
    assert learning_total == LEARNING_ACTUAL_PER_STEP * len(CHECKPOINT_STEPS)

    snapshot = accounting.snapshot(EXP_ID)
    assert snapshot["settled_total"] == learning_total + INFERENCE_ACTUAL
    assert snapshot["open_total"] == 0  # both phases settled, none left open
    # No double count: the two reservation ids are distinct and each settled once.
    assert reservations.learning_reservation_id != reservations.inference_reservation_id

    _record(
        "separate_budgets",
        {
            "learning_settled": learning_total,
            "inference_settled": INFERENCE_ACTUAL,
            "settled_total": snapshot["settled_total"],
            "learning_reservation": reservations.learning_reservation_id,
            "inference_reservation": reservations.inference_reservation_id,
        },
    )


# --------------------------------------------------------------------------
# counterexamples (FOLLOWUP_TDD F16 "反例") — all measured
# --------------------------------------------------------------------------


def test_counterexample_interrupted_job_without_checkpoint_is_not_adopted() -> None:
    client = _FakeLightningClient()
    registry = JobRegistry()
    accounting = Budget(limit_micro_usd=LIMIT)
    request = _request()

    job, _ = start_job(client, registry, JOB_ID, request)
    job = interrupt_at_boundary(job)  # interrupted before any checkpoint registered

    decision = adoption_decision(job, budget_ok=True, gate_status="PASS")
    assert decision.adopted is False
    assert "no_registered_checkpoint" in decision.reasons
    # Recovery is also refused without a registered checkpoint.
    with pytest.raises(AgentLightningBridgeError):
        resume_job(client, job, accounting=accounting, experiment_id=EXP_ID)

    _record("counterexample_interrupted_no_checkpoint", {"rejected": True})


def test_counterexample_corrupt_checkpoint_digest_mismatch_rejected_parent_kept() -> (
    None
):
    client = _FakeLightningClient(corrupt_checkpoint=True)
    registry = JobRegistry()
    request = _request()

    job, _ = start_job(client, registry, JOB_ID, request)
    # Register a good checkpoint first so the parent version exists.
    good_client = _FakeLightningClient()
    job = register_checkpoint(good_client, job, step=1, learning_cost=_learning_cost())
    parent = job.last_checkpoint
    assert parent is not None

    # A corrupt checkpoint (declared digest != recomputed) is rejected and the
    # parent checkpoint version is kept unchanged.
    with pytest.raises(AgentLightningBridgeError):
        register_checkpoint(client, job, step=2, learning_cost=_learning_cost())
    assert job.last_checkpoint == parent
    assert len(job.checkpoints) == 1

    _record(
        "counterexample_corrupt_checkpoint", {"rejected": True, "parent_kept": True}
    )


def test_counterexample_gpu_budget_shortage_is_not_adopted() -> None:
    # Simulate the unmet G3 GPU gate as a budget shortage: the learning
    # reservation cannot be made within the limit, so the job is not adopted.
    accounting = Budget(limit_micro_usd=100)  # far below LEARNING_LIMIT
    with pytest.raises(BudgetError):
        reserve_phase_budgets(
            accounting,
            EXP_ID,
            learning_limit=LEARNING_LIMIT,
            inference_limit=INFERENCE_LIMIT,
        )

    client = _FakeLightningClient()
    registry = JobRegistry()
    request = _request()
    job, _ = start_job(client, registry, JOB_ID, request)
    decision = adoption_decision(job, budget_ok=False, gate_status="PASS")
    assert decision.adopted is False
    assert "budget_shortage" in decision.reasons

    _record("counterexample_gpu_budget_shortage", {"rejected": True})


def test_duplicate_job_resubmission_is_refused_and_idempotent() -> None:
    client = _FakeLightningClient()
    registry = JobRegistry()
    request = _request()

    first, first_outcome = start_job(client, registry, JOB_ID, request)
    assert first_outcome == "new"
    assert client.train_calls == 1

    # Same job id + same content -> idempotent: no second client call.
    second, second_outcome = start_job(client, registry, JOB_ID, request)
    assert second_outcome == "idempotent"
    assert client.train_calls == 1
    assert second.job_id == first.job_id

    # Same job id + different content -> refused (duplicate guard).
    other = _request(candidate_hash="d" * 64)
    with pytest.raises(AgentLightningBridgeError):
        start_job(client, registry, JOB_ID, other)
    assert client.train_calls == 1

    _record("duplicate_job_guard", {"idempotent": True, "conflict_refused": True})


# --------------------------------------------------------------------------
# reproduction + independent evaluation (F02 fresh ID) + promotion boundary
# --------------------------------------------------------------------------


def test_reproduction_with_allowed_data_reproduces_digests_under_fresh_evaluation_ids() -> (
    None
):
    # Run the pipeline twice over the same allowed data.
    _, _, _, job_a, rollout_a, _, _ = _run_pipeline()
    _, _, _, job_b, rollout_b, _, _ = _run_pipeline()

    # Allowed-data + artifact digests reproduce exactly.
    assert rollout_a.digest == rollout_b.digest
    assert [cp.digest for cp in job_a.checkpoints] == [
        cp.digest for cp in job_b.checkpoints
    ]
    assert [cp.model_digest for cp in job_a.checkpoints] == [
        cp.model_digest for cp in job_b.checkpoints
    ]
    # Unallowed data is refused before any client call.
    with pytest.raises(AgentLightningBridgeError):
        run_rollout(
            _FakeLightningClient(),
            _request(dataset_ref="fixture://secret-dataset"),
            allowed_dataset_refs=ALLOWED_REFS,
            inference_cost=_inference_cost(),
        )

    # Independent evaluation under a fresh evaluation ID each time (F02).
    evaluator = _FakeEvaluator()
    outcome_a = independent_evaluation(
        evaluator,
        job=job_a,
        baseline=_baseline_result(),
        candidate=_candidate_result(job_a),
        policy={},
    )
    outcome_b = independent_evaluation(
        evaluator,
        job=job_b,
        baseline=_baseline_result(),
        candidate=_candidate_result(job_b),
        policy={},
    )
    assert isinstance(outcome_a, IndependentEvaluationOutcome)
    assert len(outcome_a.evaluation_id) == 32  # fresh evaluation ID (F02)
    assert outcome_a.evaluation_id != outcome_b.evaluation_id  # never reused
    assert outcome_a.artifact_digests["rollout_output"] == rollout_a.digest
    assert (
        outcome_a.artifact_digests["model_artifact"]
        == job_a.last_checkpoint.model_digest
    )  # type: ignore[union-attr]

    _record(
        "reproduction_independent_evaluation",
        {
            "rollout_digest": rollout_a.digest,
            "checkpoint_digest": job_a.last_checkpoint.digest,  # type: ignore[union-attr]
            "model_digest": job_a.last_checkpoint.model_digest,  # type: ignore[union-attr]
            "evaluation_id_a": outcome_a.evaluation_id,
            "evaluation_id_b": outcome_b.evaluation_id,
            "evaluation_ids_distinct": outcome_a.evaluation_id
            != outcome_b.evaluation_id,
        },
    )


def _baseline_result() -> ExecutionResult:
    return ExecutionResult(
        config_hash=CANDIDATE_HASH,
        task_revision="r1",
        environment_revision="env-f16",
        terminal_status="SUCCEEDED",
        output={"returncode": 0},
        cost_breakdown=_inference_cost(),
        verifier_revision="verifier-1",
    )


def _candidate_result(job: TrainingJob) -> ExecutionResult:
    return ExecutionResult(
        config_hash=job.last_checkpoint.digest
        if job.last_checkpoint
        else CANDIDATE_HASH,
        task_revision="r1",
        environment_revision="env-f16",
        terminal_status="SUCCEEDED",
        output={"returncode": 0},
        cost_breakdown=_learning_cost(),
        verifier_revision="verifier-1",
    )


def test_training_completion_notice_grants_no_promotion_authority() -> None:
    # FOLLOWUP_DDD: an external training-completion notice never carries
    # promotion authority; promotion stays unconnected.  Even when a promote
    # port is handed to the notification handler, it must never be invoked.
    _, _, _, job, _, _, _ = _run_pipeline()
    tripwire = _PromotionTripwire()

    notice = notify_training_completion(job, promote=tripwire)
    assert isinstance(notice, TrainingCompletionNotice)
    assert notice.job_id == JOB_ID
    assert notice.promotion_authority is False
    assert tripwire.calls == []  # promotion port never invoked by the notice path

    # Adoption is a separate, explicitly gated decision (not notice-driven).
    decision = adoption_decision(job, budget_ok=True, gate_status="PASS")
    assert decision.adopted is True

    _record("promotion_boundary", {"promotion_authority": False, "promote_calls": 0})


# --------------------------------------------------------------------------
# real-SDK honest record (skip != PASS)
# --------------------------------------------------------------------------


def test_real_training_is_recorded_not_run() -> None:
    assert REAL_SDK_STATUS == "NOT_RUN"
    assert REAL_SDK_REVISION == PINNED_REVISION
    assert REAL_SDK_INSTALL_COMMAND is None  # catalog install_command: null
    assert REAL_SDK_REASON  # non-empty justification
    assert "G3" in REAL_TRAINING_GATES  # GPU gate recorded
    assert REAL_TRAINING_GATES  # non-empty

    catalog = yaml.safe_load(CATALOG_PATH.read_text())
    entry = next(a for a in catalog["candidates"] if a["id"] == "agent-lightning")
    # F17 台帳決定（controller）: stage 昇格 I0→I1（fake-upstream 契約 bridge 実装・実学習は G3 BLOCKED）。
    # conscious pin update — drift 防止は維持し、履歴（stage_history）保持も主張する。
    assert entry["integration_stage"] == "I1"
    assert entry["status"] == "FAKE_UPSTREAM_CONTRACT_IMPLEMENTED_OFFLINE"
    assert entry["stage_history"][-1]["integration_stage"] == "I0"
    assert entry["revision"] == PINNED_REVISION
    assert entry["install_command"] is None
    assert entry["blocker"]
    # constants must not drift from the catalog record
    assert REAL_SDK_INSTALL_COMMAND == entry["install_command"]

    # no real Agent Lightning SDK module was imported anywhere in this run
    assert not any(
        name == "agent_lightning" or name.startswith("agent_lightning.")
        for name in sys.modules
    )

    _record(
        "real_sdk",
        {
            "status": REAL_SDK_STATUS,
            "reason": REAL_SDK_REASON,
            "install_command": REAL_SDK_INSTALL_COMMAND,
            "revision": REAL_SDK_REVISION,
            "gates": list(REAL_TRAINING_GATES),
            "catalog_blocker": entry["blocker"],
        },
    )
