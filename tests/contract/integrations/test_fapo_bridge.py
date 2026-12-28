"""F15 (Issue #29): Cisco FAPO whole-chain bridge contract tests.

Evidence categories are labeled per test (FOLLOWUP_TDD F15 counterexample
rule — offline and real-SDK evidence must stay separated):

- ``offline (fake)``: system python, an injected fake FAPO chain client and
  synthetic chain fixture; no hephaestus/FAPO SDK/CLI import or execution.
  The bridge drives multi-stage chain candidates through the injected
  boundary, exports the full config (order preserved), proves lossless
  re-import (A04 export/re-import identical hash + stage order match),
  re-evaluates the final chain config under a fresh evaluation ID with all
  stage costs included (A09, F02 convention), and promotes only on a
  passing gate plus generation CAS (R06).
- ``real-SDK``: NOT_RUN/BLOCKED.  The catalog (``oss_adapters.yaml``)
  records cisco-fapo at I1 FAKE_UPSTREAM_CONTRACT_IMPLEMENTED_OFFLINE (F17
  stage promotion from I0; history retained in ``stage_history``): the
  install is a GitHub-source editable install (``python -m pip install -e .``,
  not executed; not PyPI) and tenant configuration, API credentials, chain
  dataset, and fixed-version offline contract run remain unresolved.  The
  real CLI is not cloned or executed without controller approval.
  skip != PASS; the real-SDK side of O07/C03 stays honestly unmet.

Per-product C-condition mapping for the offline side lives in
var/runs/acceptance-followup-20261228/f15-report.md.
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
    export_candidate_config,
    import_candidate_config,
)
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.execution import (
    NOT_APPLICABLE,
    CostBreakdown,
    ExecutionResult,
)
from optimizer_platform.integrations.optimizers.cisco_fapo import (
    REAL_SDK_INSTALL_COMMAND,
    REAL_SDK_REASON,
    REAL_SDK_REVISION,
    REAL_SDK_STATUS,
    ChainCandidate,
    ChainEvaluation,
    ChainRun,
    CiscoFAPOBridgeError,
    export_chain,
    full_config_from_chain,
    import_chain,
    independent_chain_evaluation,
    promote_confirmed,
    redact_secrets,
    run_chain_optimization,
)

CATALOG_PATH = Path(__file__).resolve().parents[3] / "catalog" / "oss_adapters.yaml"

# Fixed-version pin recorded in catalog/oss_adapters.yaml (revision field).
PINNED_REVISION = "2b00a751d278b4a7e770ffdd1af9a0e6597dc29c"

PARENT_CONFIG: dict[str, Any] = {"workspace_profile": "local", "model_ref": "base"}

# Synthetic chain fixture (fake client; the real chain dataset is NOT_RUN).
CHAIN_PLAN: tuple[str, ...] = ("stage-1", "stage-2", "stage-3")
STAGE_CHANGES: dict[str, dict[str, Any]] = {
    "stage-1": {"prompt_ref": "fapo-chain-stage-1"},
    "stage-2": {"agent_count": 2},
    "stage-3": {"verification_order": ["score", "judge"]},
}
# Credential sentinel for the contamination counterexample.  The value must
# never appear in evidence, reports, or exception messages (key paths only).
SECRET_SENTINEL = "FAPO-FAKE-CREDENTIAL-9f3a"
SECRET_SENTINELS = (SECRET_SENTINEL,)


def _stage_outputs(*, omit: tuple[str, ...] = (), extra_stage: Any = None):
    """Build the fake client's stage list from the synthetic fixture."""

    stages = []
    for name in CHAIN_PLAN:
        if name in omit:
            continue
        cost = {
            "stage-1": _cost(candidate_generation=120),
            "stage-2": _cost(judge=80),
            "stage-3": _cost(local_compute=10),
        }[name]
        stages.append(
            {"name": name, "changes": dict(STAGE_CHANGES[name]), "cost": cost}
        )
    if extra_stage is not None:
        stages.append(extra_stage)
    return stages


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


# --------------------------------------------------------------------------
# evidence collection (F15_EVIDENCE_PATH; serial tests, atomic replace)
# --------------------------------------------------------------------------

_EVIDENCE_PATH = os.environ.get("F15_EVIDENCE_PATH")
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


class _FakeCiscoFAPOClient:
    """Injected fake boundary for the FAPO chain-optimization client.

    Output shapes (duck-typed; the real CLI is NOT_RUN):
    ``propose_chain(parent, context)`` ->
    ``{"plan": [...], "stages": [{"name", "changes", "cost"}...], ...}``
    """

    revision = PINNED_REVISION

    def __init__(
        self,
        *,
        plan: tuple[str, ...] | None = None,
        stages: list[dict[str, Any]] | None = None,
        output: dict[str, Any] | None = None,
    ) -> None:
        self._plan = list(plan if plan is not None else CHAIN_PLAN)
        self._stages = stages if stages is not None else _stage_outputs()
        self._output = output
        self.calls: list[tuple[CandidateVersion, dict[str, Any]]] = []

    def propose_chain(
        self, parent: CandidateVersion, context: dict[str, Any]
    ) -> dict[str, Any]:
        self.calls.append((parent, context))
        if self._output is not None:
            return dict(self._output)
        return {"plan": list(self._plan), "stages": [dict(s) for s in self._stages]}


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


class _FakePromotePort:
    """Generation-CAS promotion port mirroring SqliteStore.promote semantics."""

    def __init__(self, generation: int = 0) -> None:
        self.generation = generation
        self.calls: list[tuple[str, str, int]] = []  # successful promotions only
        self.attempts: list[tuple[str, str, int]] = []  # every port invocation

    def __call__(
        self, candidate_hash: str, evaluated_hash: str, expected_generation: int
    ) -> bool:
        self.attempts.append((candidate_hash, evaluated_hash, expected_generation))
        if expected_generation != self.generation:
            raise ValueError(
                f"expected generation {expected_generation}, found {self.generation}"
            )
        self.calls.append((candidate_hash, evaluated_hash, expected_generation))
        self.generation += 1
        return True


def _result(config_hash: str) -> ExecutionResult:
    return ExecutionResult(
        config_hash=config_hash,
        task_revision="r1",
        environment_revision="env-f15",
        terminal_status="SUCCEEDED",
        output={"returncode": 0},
        cost_breakdown=_cost(local_compute=10),
        verifier_revision="verifier-1",
    )


def _stage_cost_record(cost: CostBreakdown | None) -> dict[str, Any] | None:
    if cost is None:
        return None
    return {
        category: getattr(cost, category)
        for category in (
            "target_agent",
            "candidate_generation",
            "reflection",
            "judge",
            "retries",
            "local_compute",
        )
    }


# --------------------------------------------------------------------------
# main path: Given/When/Then (FOLLOWUP_TDD F15)
# --------------------------------------------------------------------------


def test_chain_export_reimports_identical_hash_and_order_then_reevaluates() -> None:
    # Given: fixed-version fake client (revision pinned like the catalog record)
    client = _FakeCiscoFAPOClient()
    parent = CandidateVersion(config=dict(PARENT_CONFIG))
    pre_chain_hash = parent.hash

    # When: the multi-stage chain candidate is optimized through the boundary
    run = run_chain_optimization(client, parent, {})

    assert isinstance(run, ChainRun)
    assert run.revision == PINNED_REVISION
    assert run.stage_order == CHAIN_PLAN
    assert len(client.calls) == 1

    # Then: the whole chain exports to a full config and re-imports with the
    # identical hash (A04) and the stage order preserved (order match).
    candidate = full_config_from_chain(parent, run)
    assert isinstance(candidate, ChainCandidate)
    exported = export_chain(candidate)
    assert [stage["name"] for stage in exported["stages"]] == list(CHAIN_PLAN)

    reimported = import_chain(exported, expected_stage_order=run.stage_order)
    composed_hash = candidate.hash
    assert reimported.config.hash == composed_hash  # A04 identical hash
    assert reimported.chain_digest == candidate.chain_digest
    assert composed_hash != pre_chain_hash
    assert set(candidate.to_payload()) >= set(PARENT_CONFIG)

    # A04 at the candidate-contract level: export -> re-import keeps the hash
    contract_reimported = import_candidate_config(
        export_candidate_config(candidate.config), expected_hash=composed_hash
    )
    assert contract_reimported.hash == composed_hash

    # re-acquisition order drift is refused (order match on re-import)
    tampered = json.loads(json.dumps(exported))
    tampered["stages"] = [
        tampered["stages"][1],
        tampered["stages"][0],
        tampered["stages"][2],
    ]
    with pytest.raises(CiscoFAPOBridgeError, match="order"):
        import_chain(tampered, expected_stage_order=run.stage_order)

    # A09: the final chain config is re-evaluated under a fresh evaluation ID,
    # with all stage costs included (per-stage totals + overall total).
    evaluator = _FakeEvaluator()
    evaluation = independent_chain_evaluation(
        evaluator,
        baseline=_result(pre_chain_hash),
        candidate=_result(composed_hash),
        policy=None,
        stage_costs=run.stage_costs,
    )
    assert isinstance(evaluation, ChainEvaluation)
    assert evaluator.calls == 1
    assert len(evaluation.evaluation_id) == 32  # fresh evaluation ID (F02)
    assert evaluation.gate_status == "PASS"
    assert evaluation.stage_cost_totals == {
        "stage-1": 120,
        "stage-2": 80,
        "stage-3": 10,
    }
    assert evaluation.total_stage_cost == 210  # all stage costs included

    # promotion only on gate pass + generation CAS (R06)
    port = _FakePromotePort(generation=0)
    decision = promote_confirmed(
        evaluation, candidate_hash=composed_hash, promote=port, expected_generation=0
    )
    assert decision.promoted is True
    assert port.calls == [(composed_hash, composed_hash, 0)]

    # protected context is refused before any client call (C04, offline side)
    refusal_client = _FakeCiscoFAPOClient()
    with pytest.raises(ValueError, match="protected"):
        run_chain_optimization(refusal_client, parent, {"hidden_tests": ["x"]})
    assert refusal_client.calls == []

    _record(
        "main_path",
        {
            "revision": run.revision,
            "parent_hash": pre_chain_hash,
            "composed_hash": composed_hash,
            "reimport_hash": reimported.config.hash,
            "contract_reimport_hash": contract_reimported.hash,
            "chain_digest": candidate.chain_digest,
            "stage_order": list(run.stage_order),
            "order_drift_rejected": True,
            "evaluation_id": evaluation.evaluation_id,
            "gate_status": evaluation.gate_status,
            "total_stage_cost": evaluation.total_stage_cost,
            "promoted": decision.promoted,
            "stage_costs": {
                stage: _stage_cost_record(cost)
                for stage, cost in run.stage_costs.items()
            },
        },
    )


# --------------------------------------------------------------------------
# stage-separated costs (F02/F05/F12/F14 convention, C05)
# --------------------------------------------------------------------------


def test_stage_costs_are_recorded_per_stage_with_separated_total() -> None:
    client = _FakeCiscoFAPOClient()
    parent = CandidateVersion(config=dict(PARENT_CONFIG))

    run = run_chain_optimization(client, parent, {})

    assert set(run.stage_costs) == set(CHAIN_PLAN)
    totals = {}
    for stage, cost in run.stage_costs.items():
        assert isinstance(cost, CostBreakdown)
        assert not cost.has_unknown()  # accounted, no unknown categories
        totals[stage] = cost.total()
    # stage-1 120 + stage-2 80 + stage-3 10, kept separate (no merged total)
    assert totals == {"stage-1": 120, "stage-2": 80, "stage-3": 10}
    _record("stage_costs", {**totals, "total": 210})


# --------------------------------------------------------------------------
# counterexample 1: a chain stage is missing (plan coverage)
# --------------------------------------------------------------------------


def test_counterexample_missing_stage_is_rejected() -> None:
    parent = CandidateVersion(config=dict(PARENT_CONFIG))
    pre_hash = parent.hash

    # stage-2 is declared in the plan but missing from the chain output
    client = _FakeCiscoFAPOClient(stages=_stage_outputs(omit=("stage-2",)))
    with pytest.raises(CiscoFAPOBridgeError, match="missing"):
        run_chain_optimization(client, parent, {})
    assert len(client.calls) == 1  # the client ran; the bridge refused the output

    # an extra stage outside the plan is refused as well
    extra_client = _FakeCiscoFAPOClient(
        stages=_stage_outputs(
            extra_stage={"name": "stage-x", "changes": {"agent_count": 1}, "cost": None}
        )
    )
    with pytest.raises(CiscoFAPOBridgeError, match="outside the declared plan"):
        run_chain_optimization(extra_client, parent, {})

    # order drift against the plan is refused
    reordered_client = _FakeCiscoFAPOClient(
        plan=("stage-2", "stage-1", "stage-3"),
        stages=_stage_outputs(),
    )
    with pytest.raises(CiscoFAPOBridgeError, match="order"):
        run_chain_optimization(reordered_client, parent, {})

    # the parent version is never touched by a refused chain
    assert parent.hash == pre_hash
    _record("counterexample_missing_stage", "rejected")


# --------------------------------------------------------------------------
# counterexample 2: credential contamination (redaction boundary)
# --------------------------------------------------------------------------


def test_counterexample_credential_contamination_is_rejected() -> None:
    parent = CandidateVersion(config=dict(PARENT_CONFIG))
    contaminated = _stage_outputs()
    contaminated[1]["changes"]["api_key"] = SECRET_SENTINEL

    client = _FakeCiscoFAPOClient(stages=contaminated)
    with pytest.raises(CiscoFAPOBridgeError, match="credential") as excinfo:
        run_chain_optimization(client, parent, {})

    # the refusal names the offending key paths only — never the secret value
    message = str(excinfo.value)
    assert "api_key" in message
    assert SECRET_SENTINEL not in message
    # no candidate was produced: promotion is impossible for a contaminated run
    assert not _EVIDENCE.get("credential_candidate_hash")

    # the redaction boundary (same _SECRET_KEY_PARTS convention as the
    # telemetry sink) redacts the value when evidence is assembled
    redacted = redact_secrets({"api_key": SECRET_SENTINEL, "prompt_ref": "ok"})
    assert redacted == {"api_key": "[REDACTED]", "prompt_ref": "ok"}
    assert SECRET_SENTINEL not in json.dumps(redacted)

    _record(
        "counterexample_credential_contamination",
        {"rejected": True, "redaction_boundary": "key_parts_only"},
    )


# --------------------------------------------------------------------------
# counterexample 3: partial candidate score reuse (A09 requires re-evaluation)
# --------------------------------------------------------------------------


def test_counterexample_partial_score_reuse_is_rejected() -> None:
    parent = CandidateVersion(config=dict(PARENT_CONFIG))

    # chain-level: scores only, no stage configs at all
    score_only_client = _FakeCiscoFAPOClient(output={"scores": {"task-a": 0.9}})
    with pytest.raises(CiscoFAPOBridgeError, match="partial candidate score reuse"):
        run_chain_optimization(score_only_client, parent, {})

    # stage-level: one stage carries scores instead of config changes
    stage_score_client = _FakeCiscoFAPOClient(
        stages=[
            {
                "name": "stage-1",
                "changes": dict(STAGE_CHANGES["stage-1"]),
                "cost": _cost(candidate_generation=120),
            },
            {"name": "stage-2", "scores": {"task-b": 0.8}, "cost": _cost(judge=80)},
            {
                "name": "stage-3",
                "changes": dict(STAGE_CHANGES["stage-3"]),
                "cost": _cost(local_compute=10),
            },
        ]
    )
    with pytest.raises(CiscoFAPOBridgeError, match="partial candidate score reuse"):
        run_chain_optimization(stage_score_client, parent, {})

    _record("counterexample_partial_score_reuse", "rejected")


# --------------------------------------------------------------------------
# unaccounted stage cost blocks promotion (F12 hold convention)
# --------------------------------------------------------------------------


def test_unaccounted_stage_cost_blocks_promotion() -> None:
    parent = CandidateVersion(config=dict(PARENT_CONFIG))
    candidate_hash = "0" * 64
    port = _FakePromotePort(generation=0)

    # (a) one stage cost missing entirely
    missing_cost = _stage_outputs()
    missing_cost[1]["cost"] = None
    client = _FakeCiscoFAPOClient(stages=missing_cost)
    run = run_chain_optimization(client, parent, {})
    evaluator = _FakeEvaluator()
    evaluation = independent_chain_evaluation(
        evaluator,
        baseline=_result(parent.hash),
        candidate=_result(candidate_hash),
        policy=None,
        stage_costs=run.stage_costs,
    )
    assert evaluation.gate_status == "INCONCLUSIVE"
    assert "unaccounted_stage_cost" in evaluation.reasons
    assert evaluator.calls == 0  # held before evaluation, not promoted
    assert len(evaluation.evaluation_id) == 32
    decision = promote_confirmed(
        evaluation,
        candidate_hash=candidate_hash,
        promote=port,
        expected_generation=0,
    )
    assert decision.promoted is False
    assert port.calls == []

    # (b) stage cost present but with unknown categories
    unknown_cost = _stage_outputs()
    unknown_cost[1]["cost"] = CostBreakdown()
    client_unknown = _FakeCiscoFAPOClient(stages=unknown_cost)
    run_unknown = run_chain_optimization(client_unknown, parent, {})
    evaluation_unknown = independent_chain_evaluation(
        _FakeEvaluator(),
        baseline=_result(parent.hash),
        candidate=_result(candidate_hash),
        policy=None,
        stage_costs=run_unknown.stage_costs,
    )
    assert evaluation_unknown.gate_status == "INCONCLUSIVE"
    assert "unaccounted_stage_cost" in evaluation_unknown.reasons
    _record("unaccounted_stage_cost", "promotion_blocked")


# --------------------------------------------------------------------------
# promotion gate: pass + generation CAS only (F02/R06)
# --------------------------------------------------------------------------


def test_promotion_requires_gate_pass_and_generation_cas() -> None:
    parent = CandidateVersion(config=dict(PARENT_CONFIG))
    client = _FakeCiscoFAPOClient()
    run = run_chain_optimization(client, parent, {})
    candidate = full_config_from_chain(parent, run)
    candidate_hash = candidate.hash

    # gate FAIL -> no promotion call at all
    fail_evaluation = independent_chain_evaluation(
        _FakeEvaluator(gate_status="FAIL"),
        baseline=_result(parent.hash),
        candidate=_result(candidate_hash),
        policy=None,
        stage_costs=run.stage_costs,
    )
    fail_port = _FakePromotePort(generation=0)
    fail_decision = promote_confirmed(
        fail_evaluation,
        candidate_hash=candidate_hash,
        promote=fail_port,
        expected_generation=0,
    )
    assert fail_decision.promoted is False
    assert fail_port.calls == []

    # gate PASS + matching generation -> one CAS call
    pass_evaluation = independent_chain_evaluation(
        _FakeEvaluator(gate_status="PASS"),
        baseline=_result(parent.hash),
        candidate=_result(candidate_hash),
        policy=None,
        stage_costs=run.stage_costs,
    )
    port = _FakePromotePort(generation=0)
    decision = promote_confirmed(
        pass_evaluation,
        candidate_hash=candidate_hash,
        promote=port,
        expected_generation=0,
    )
    assert decision.promoted is True
    assert port.calls == [(candidate_hash, candidate_hash, 0)]

    # gate PASS + stale generation -> CAS refusal propagates, no promotion
    with pytest.raises(ValueError, match="generation"):
        promote_confirmed(
            pass_evaluation,
            candidate_hash=candidate_hash,
            promote=port,
            expected_generation=7,
        )
    assert port.calls == [(candidate_hash, candidate_hash, 0)]  # no second promotion
    assert port.attempts[-1] == (candidate_hash, candidate_hash, 7)  # CAS refused
    assert port.generation == 1
    _record("promotion_cas", "pass_only_with_matching_generation")


# --------------------------------------------------------------------------
# secret values never enter evidence (grep demonstration, in-test scan)
# --------------------------------------------------------------------------


def test_secret_values_never_enter_evidence() -> None:
    # every value recorded so far in this run must be free of secret sentinels
    blob = json.dumps(_EVIDENCE, ensure_ascii=False, sort_keys=True)
    for sentinel in SECRET_SENTINELS:
        assert sentinel not in blob
    if _EVIDENCE_PATH and Path(_EVIDENCE_PATH).exists():
        file_blob = Path(_EVIDENCE_PATH).read_text(encoding="utf-8")
        for sentinel in SECRET_SENTINELS:
            assert sentinel not in file_blob
    _record("secret_evidence_scan", "no_secret_values")


# --------------------------------------------------------------------------
# real SDK: honest NOT_RUN record (skip != PASS)
# --------------------------------------------------------------------------


def test_real_sdk_workflow_is_recorded_not_run() -> None:
    assert REAL_SDK_STATUS == "NOT_RUN"
    assert REAL_SDK_REVISION == PINNED_REVISION
    assert "not executed" in REAL_SDK_INSTALL_COMMAND
    assert REAL_SDK_REASON  # non-empty justification

    catalog = yaml.safe_load(CATALOG_PATH.read_text())
    entry = next(a for a in catalog["candidates"] if a["id"] == "cisco-fapo")
    # F17 台帳決定（controller）: stage 昇格 I0→I1（fake-upstream 契約 bridge 実装）。
    # conscious pin update — drift 防止は維持し、履歴（stage_history）保持も主張する。
    assert entry["integration_stage"] == "I1"
    assert entry["status"] == "FAKE_UPSTREAM_CONTRACT_IMPLEMENTED_OFFLINE"
    assert entry["stage_history"][-1]["integration_stage"] == "I0"
    assert entry["revision"] == PINNED_REVISION
    assert "not executed" in entry["install_command"]
    assert entry["blocker"]
    assert "chain_optimization" in entry["capabilities"]
    # constants must not drift from the catalog record
    assert (
        entry["install_command"].split(" (")[0]
        == REAL_SDK_INSTALL_COMMAND.split(" (")[0]
    )

    # no FAPO/hephaestus SDK module was imported anywhere in this run
    assert not any(
        name == "hephaestus" or name.startswith("hephaestus.") for name in sys.modules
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
