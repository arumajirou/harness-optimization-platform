"""F12 (Issue #26): Harness² Propose–Probe–Compose bridge contract tests.

Evidence categories are labeled per test (FOLLOWUP_TDD F12 counterexample
rule — offline and real-SDK evidence must stay separated):

- ``offline (fake)``: system python, an injected fake harness2 workflow
  client; no harness2 SDK/CLI import or execution.  The bridge restores the
  composed stage output to a full config (A04 export/re-import identical
  hash), re-evaluates it under a fresh evaluation ID (A09, F02 convention),
  and promotes only on a passing gate plus generation CAS (R06).
- ``real-SDK``: NOT_RUN/BLOCKED.  The catalog (``oss_adapters.yaml``) records
  harness2 at I1 FAKE_UPSTREAM_CONTRACT_IMPLEMENTED_OFFLINE (F17 stage
  promotion from I0; history retained in ``stage_history``): the install is a
  GitHub-source editable install (``uv pip install -e '.[render]'``, not
  executed; not PyPI) and executor/benchmark dependencies, fixed-version
  offline run, and result mapping remain unverified.  The real CLI is not
  cloned or executed without controller approval.  skip != PASS; the real-SDK
  side of O05/C03 stays honestly unmet.

Per-product C-condition mapping for the offline side lives in
var/runs/acceptance-followup-20261228/f12-report.md.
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
    ExecutionRequest,
    ExecutionResult,
)
from optimizer_platform.integrations.optimizers.harness2 import (
    REAL_SDK_INSTALL_COMMAND,
    REAL_SDK_REASON,
    REAL_SDK_REVISION,
    REAL_SDK_STATUS,
    Harness2BridgeError,
    WorkflowRun,
    full_config_from_harness2,
    independent_confirmation,
    promote_confirmed,
    run_propose_probe_compose,
)
from optimizer_platform.modules.optimization.surface_matrix import (
    BASELINE_CONFIG,
    FIXED_TASK,
    build_matrix,
)

CATALOG_PATH = Path(__file__).resolve().parents[3] / "catalog" / "oss_adapters.yaml"

# Fixed-version pin recorded in catalog/oss_adapters.yaml (revision field).
PINNED_REVISION = "6868817518876de8fd170c6a8354daca273b6191"

PARENT_CONFIG: dict[str, Any] = {"workspace_profile": "local", "model_ref": "base"}
DEFAULT_CHANGES: dict[str, Any] = {"agent_count": 2, "verification_order": ["score"]}

_DEFAULT = object()  # distinguishes "not passed" from an explicit None probe cost


# --------------------------------------------------------------------------
# evidence collection (F12_EVIDENCE_PATH; serial tests, atomic replace)
# --------------------------------------------------------------------------

_EVIDENCE_PATH = os.environ.get("F12_EVIDENCE_PATH")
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


def _load_evidence() -> dict[str, Any]:
    if _EVIDENCE_PATH and Path(_EVIDENCE_PATH).exists():
        return json.loads(Path(_EVIDENCE_PATH).read_text())
    return {}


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


class _FakeHarness2Client:
    """Injected fake boundary for the harness2-demo Propose–Probe–Compose workflow.

    Stage output shapes (duck-typed; the real CLI is NOT_RUN):
    - ``propose(parent, context)`` -> ``{"changes": {...}, "cost": CostBreakdown}``
    - ``probe(partial)``           -> ``{"scores": {...}, "cost": CostBreakdown}``
    - ``compose(probe_out)``       -> ``{"config": {...full config...}, "cost": ...}``
    """

    revision = PINNED_REVISION

    def __init__(
        self,
        *,
        changes: dict[str, Any] | None = None,
        probe_cost: Any = _DEFAULT,
        composed_config: dict[str, Any] | None = None,
        compose_cost: CostBreakdown | None = None,
        compose_output: dict[str, Any] | None = None,
    ) -> None:
        self._changes = dict(changes if changes is not None else DEFAULT_CHANGES)
        self._probe_cost = _cost(judge=80) if probe_cost is _DEFAULT else probe_cost
        self._composed_config = composed_config
        self._compose_cost = (
            compose_cost if compose_cost is not None else _cost(local_compute=10)
        )
        self._compose_output = compose_output
        self.calls: list[tuple[str, Any]] = []

    def propose(
        self, parent: CandidateVersion, context: dict[str, Any]
    ) -> dict[str, Any]:
        self.calls.append(("propose", (parent, context)))
        return {"changes": dict(self._changes), "cost": _cost(candidate_generation=120)}

    def probe(self, partial: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(("probe", partial))
        return {"scores": {"task-a": 0.75}, "cost": self._probe_cost}

    def compose(self, probe_out: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(("compose", probe_out))
        if self._compose_output is not None:
            return dict(self._compose_output)
        config = (
            dict(self._composed_config)
            if self._composed_config is not None
            else {**PARENT_CONFIG, **self._changes}
        )
        return {"config": config, "cost": self._compose_cost}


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


class _FakeMatrixExecutor:
    """Minimal ExecutorPort for reusing the F11 build_matrix explorer offline.

    Mirrors a few H-surface fields into execution metadata so that real
    behaviour deltas (not stored keys) decide adoption, like F11.
    """

    def __init__(self) -> None:
        self.calls: list[ExecutionRequest] = []

    def run(self, request: ExecutionRequest) -> ExecutionResult:
        self.calls.append(request)
        config = dict(request.config or {})
        tool_policy = config.get("tool_policy")
        selected_tool = "tool_a"
        if isinstance(tool_policy, dict):
            priority = tool_policy.get("priority")
            if isinstance(priority, list) and priority:
                selected_tool = str(priority[0])
        return ExecutionResult(
            config_hash=request.config_hash,
            task_revision=request.task_revision,
            environment_revision=request.environment_revision,
            terminal_status="SUCCEEDED",
            output={
                "returncode": 0,
                "workspace": "ws-f12",
                "selected_tool": selected_tool,
                "agents": config.get("agent_count", 1),
                "verification_order": config.get("verification_order", []),
            },
            cost_breakdown=_cost(local_compute=10),
            idempotency_key=request.idempotency_key,
            verifier_revision=request.verifier_revision,
            config=config,
        )


def _score_port(workspace: str, verifier_ref: str):
    return (1.0, True, None)


def _candidate_request(
    executor: _FakeMatrixExecutor, surface_id: str
) -> ExecutionRequest:
    return next(
        r for r in executor.calls if r.idempotency_key == f"{surface_id}-candidate"
    )


def _baseline_request(
    executor: _FakeMatrixExecutor, surface_id: str
) -> ExecutionRequest:
    return next(
        r for r in executor.calls if r.idempotency_key == f"{surface_id}-baseline"
    )


# --------------------------------------------------------------------------
# main path: Given/When/Then (FOLLOWUP_TDD F12)
# --------------------------------------------------------------------------


def test_propose_probe_compose_composes_full_config_and_reevaluates() -> None:
    # Given: fixed-version fake client (revision pinned like the catalog record)
    client = _FakeHarness2Client()
    parent = CandidateVersion(config=dict(PARENT_CONFIG))
    pre_compose_hash = parent.hash

    # When: propose, probe and compose run through the injected boundary
    run = run_propose_probe_compose(client, parent, {})

    assert isinstance(run, WorkflowRun)
    assert run.revision == PINNED_REVISION
    assert [stage.stage for stage in run.stages] == ["propose", "probe", "compose"]
    assert [call[0] for call in client.calls] == ["propose", "probe", "compose"]

    # Then: the composed full config re-imports to the identical hash (A04)
    composed = full_config_from_harness2(parent, run.composed_config)
    exported = composed.to_payload()
    reimported = CandidateVersion(config=exported)
    composed_hash = composed.hash
    assert reimported.hash == composed_hash
    assert composed_hash != pre_compose_hash
    assert set(composed.to_payload()) >= set(PARENT_CONFIG)

    # A09: the final composed config is re-evaluated under a fresh evaluation ID
    baseline_result = ExecutionResult(
        config_hash=pre_compose_hash,
        task_revision="r1",
        environment_revision="env-f12",
        terminal_status="SUCCEEDED",
        output={"returncode": 0},
        cost_breakdown=_cost(local_compute=10),
        verifier_revision="verifier-1",
    )
    candidate_result = ExecutionResult(
        config_hash=composed_hash,
        task_revision="r1",
        environment_revision="env-f12",
        terminal_status="SUCCEEDED",
        output={"returncode": 0},
        cost_breakdown=_cost(local_compute=10),
        verifier_revision="verifier-1",
    )
    evaluator = _FakeEvaluator()
    confirmation = independent_confirmation(
        evaluator,
        baseline=baseline_result,
        candidate=candidate_result,
        policy=None,
        stage_costs=run.stage_costs,
    )
    assert evaluator.calls == 1
    assert len(confirmation.evaluation_id) == 32  # fresh evaluation ID (F02)
    assert confirmation.gate_status == "PASS"

    # promotion only on gate pass + generation CAS (R06)
    port = _FakePromotePort(generation=0)
    decision = promote_confirmed(
        confirmation, candidate_hash=composed_hash, promote=port, expected_generation=0
    )
    assert decision.promoted is True
    assert port.calls == [(composed_hash, composed_hash, 0)]

    # protected context is refused before any client call (C04, offline side)
    refusal_client = _FakeHarness2Client()
    with pytest.raises(ValueError, match="protected"):
        run_propose_probe_compose(refusal_client, parent, {"hidden_tests": ["x"]})
    assert refusal_client.calls == []

    _record(
        "main_path",
        {
            "revision": run.revision,
            "pre_compose_hash": pre_compose_hash,
            "composed_hash": composed_hash,
            "reimport_hash": reimported.hash,
            "evaluation_id": confirmation.evaluation_id,
            "gate_status": confirmation.gate_status,
            "promoted": decision.promoted,
            "stage_costs": {
                stage: {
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
                for stage, cost in run.stage_costs.items()
            },
        },
    )


# --------------------------------------------------------------------------
# stage-separated costs (F02/F05 convention, C05)
# --------------------------------------------------------------------------


def test_stage_costs_are_recorded_per_stage() -> None:
    client = _FakeHarness2Client(
        probe_cost=_cost(judge=80),
        compose_cost=_cost(local_compute=10),
    )
    parent = CandidateVersion(config=dict(PARENT_CONFIG))

    run = run_propose_probe_compose(client, parent, {})

    assert set(run.stage_costs) == {"propose", "probe", "compose"}
    totals = {}
    for stage, cost in run.stage_costs.items():
        assert isinstance(cost, CostBreakdown)
        assert not cost.has_unknown()  # accounted, no unknown categories
        totals[stage] = cost.total()
    # propose 120 + probe 80 + compose 10, kept separate (no merged total)
    assert totals == {"propose": 120, "probe": 80, "compose": 10}
    _record("stage_costs", totals)


# --------------------------------------------------------------------------
# counterexample 1: partial candidate score reuse (upstream scores only)
# --------------------------------------------------------------------------


def test_counterexample_partial_score_reuse_is_rejected() -> None:
    client = _FakeHarness2Client(compose_output={"scores": {"task-a": 0.9}})
    parent = CandidateVersion(config=dict(PARENT_CONFIG))

    with pytest.raises(Harness2BridgeError, match="partial candidate score reuse"):
        run_propose_probe_compose(client, parent, {})

    # the workflow reached compose but produced no full config to restore
    assert [call[0] for call in client.calls] == ["propose", "probe", "compose"]
    _record("counterexample_partial_score_reuse", "rejected")


# --------------------------------------------------------------------------
# counterexample 2: missing settings in the composed config
# --------------------------------------------------------------------------


def test_counterexample_missing_settings_is_rejected() -> None:
    # composed config drops the parent's model_ref setting
    client = _FakeHarness2Client(composed_config={"workspace_profile": "local"})
    parent = CandidateVersion(config=dict(PARENT_CONFIG))

    run = run_propose_probe_compose(client, parent, {})
    with pytest.raises(Harness2BridgeError, match="missing settings"):
        full_config_from_harness2(parent, run.composed_config)
    _record("counterexample_missing_settings", "rejected")


# --------------------------------------------------------------------------
# counterexample 3: unaccounted probe cost blocks promotion
# --------------------------------------------------------------------------


def test_counterexample_unaccounted_probe_cost_blocks_promotion() -> None:
    parent = CandidateVersion(config=dict(PARENT_CONFIG))
    baseline_result = ExecutionResult(
        config_hash=parent.hash,
        task_revision="r1",
        environment_revision="env-f12",
        terminal_status="SUCCEEDED",
        output={"returncode": 0},
        cost_breakdown=_cost(local_compute=10),
        verifier_revision="verifier-1",
    )
    candidate_result = ExecutionResult(
        config_hash=canonical_hash({**PARENT_CONFIG, **DEFAULT_CHANGES}),
        task_revision="r1",
        environment_revision="env-f12",
        terminal_status="SUCCEEDED",
        output={"returncode": 0},
        cost_breakdown=_cost(local_compute=10),
        verifier_revision="verifier-1",
    )
    port = _FakePromotePort(generation=0)

    # (a) probe cost missing entirely
    client = _FakeHarness2Client(probe_cost=None)
    run = run_propose_probe_compose(client, parent, {})
    evaluator = _FakeEvaluator()
    confirmation = independent_confirmation(
        evaluator,
        baseline=baseline_result,
        candidate=candidate_result,
        policy=None,
        stage_costs=run.stage_costs,
    )
    assert confirmation.gate_status == "INCONCLUSIVE"
    assert "unaccounted_probe_cost" in confirmation.reasons
    assert evaluator.calls == 0  # held before evaluation, not promoted
    assert len(confirmation.evaluation_id) == 32
    decision = promote_confirmed(
        confirmation,
        candidate_hash=candidate_result.config_hash,
        promote=port,
        expected_generation=0,
    )
    assert decision.promoted is False
    assert port.calls == []

    # (b) probe cost present but with unknown categories
    client_unknown = _FakeHarness2Client(probe_cost=CostBreakdown())
    run_unknown = run_propose_probe_compose(client_unknown, parent, {})
    confirmation_unknown = independent_confirmation(
        _FakeEvaluator(),
        baseline=baseline_result,
        candidate=candidate_result,
        policy=None,
        stage_costs=run_unknown.stage_costs,
    )
    assert confirmation_unknown.gate_status == "INCONCLUSIVE"
    assert "unaccounted_probe_cost" in confirmation_unknown.reasons
    _record("counterexample_unaccounted_probe_cost", "promotion_blocked")


# --------------------------------------------------------------------------
# promotion gate: pass + generation CAS only (F02/R06)
# --------------------------------------------------------------------------


def test_promotion_requires_gate_pass_and_generation_cas() -> None:
    parent = CandidateVersion(config=dict(PARENT_CONFIG))
    baseline_result = ExecutionResult(
        config_hash=parent.hash,
        task_revision="r1",
        environment_revision="env-f12",
        terminal_status="SUCCEEDED",
        output={"returncode": 0},
        cost_breakdown=_cost(local_compute=10),
        verifier_revision="verifier-1",
    )
    candidate_hash = canonical_hash({**PARENT_CONFIG, **DEFAULT_CHANGES})
    candidate_result = ExecutionResult(
        config_hash=candidate_hash,
        task_revision="r1",
        environment_revision="env-f12",
        terminal_status="SUCCEEDED",
        output={"returncode": 0},
        cost_breakdown=_cost(local_compute=10),
        verifier_revision="verifier-1",
    )
    client = _FakeHarness2Client()
    run = run_propose_probe_compose(client, parent, {})

    # gate FAIL -> no promotion call at all
    fail_evaluator = _FakeEvaluator(gate_status="FAIL")
    fail_confirmation = independent_confirmation(
        fail_evaluator,
        baseline=baseline_result,
        candidate=candidate_result,
        policy=None,
        stage_costs=run.stage_costs,
    )
    fail_port = _FakePromotePort(generation=0)
    fail_decision = promote_confirmed(
        fail_confirmation,
        candidate_hash=candidate_hash,
        promote=fail_port,
        expected_generation=0,
    )
    assert fail_decision.promoted is False
    assert fail_port.calls == []

    # gate PASS + matching generation -> one CAS call
    pass_evaluator = _FakeEvaluator(gate_status="PASS")
    pass_confirmation = independent_confirmation(
        pass_evaluator,
        baseline=baseline_result,
        candidate=candidate_result,
        policy=None,
        stage_costs=run.stage_costs,
    )
    port = _FakePromotePort(generation=0)
    decision = promote_confirmed(
        pass_confirmation,
        candidate_hash=candidate_hash,
        promote=port,
        expected_generation=0,
    )
    assert decision.promoted is True
    assert port.calls == [(candidate_hash, candidate_hash, 0)]

    # gate PASS + stale generation -> CAS refusal propagates, no promotion
    with pytest.raises(ValueError, match="generation"):
        promote_confirmed(
            pass_confirmation,
            candidate_hash=candidate_hash,
            promote=port,
            expected_generation=7,
        )
    assert port.calls == [(candidate_hash, candidate_hash, 0)]  # no second promotion
    assert port.attempts[-1] == (
        candidate_hash,
        candidate_hash,
        7,
    )  # CAS attempt refused
    assert port.generation == 1
    _record("promotion_cas", "pass_only_with_matching_generation")


# --------------------------------------------------------------------------
# F11 reuse: build_matrix rows as the composed-candidate explorer
# --------------------------------------------------------------------------


def test_compose_reuses_f11_matrix_rows_as_candidate_explorer() -> None:
    executor = _FakeMatrixExecutor()
    rows = build_matrix(
        executor,
        _score_port,
        task=FIXED_TASK,
        baseline_config=dict(BASELINE_CONFIG),
    )
    adopt_fields = {row.field for row in rows if row.decision == "ADOPT"}
    assert adopt_fields == {
        "task_decomposition",
        "tool_policy",
        "verification_order",
        "agent_count",
    }

    # protected surfaces are REJECT rows and never compose inputs
    reject_fields = {row.field for row in rows if row.decision == "REJECT"}
    assert {"security_controls", "audit_policy"} <= reject_fields
    assert not ({"security_controls", "audit_policy"} & adopt_fields)

    # compose inputs come from the explorer's observed candidate configs
    base = dict(BASELINE_CONFIG)
    parent = CandidateVersion(config=base)
    changes: dict[str, Any] = {}
    for row in rows:
        if row.decision != "ADOPT":
            continue
        surface_id = row.surface_id
        if not any(
            r.idempotency_key == f"{surface_id}-candidate" for r in executor.calls
        ):
            continue  # H01: pure selector row, no executor call (handled below)
        candidate_req = _candidate_request(executor, surface_id)
        baseline_req = _baseline_request(executor, surface_id)
        candidate_config = dict(candidate_req.config or {})
        baseline_config = dict(baseline_req.config or {})
        diff = {
            key: value
            for key, value in candidate_config.items()
            if key not in baseline_config or baseline_config[key] != value
        }
        assert set(diff) == {row.field}, (surface_id, diff)
        changes[row.field] = diff[row.field]
    # H01 is the pure selector row (no executor call): its change is the F11
    # fixture, verified against the row's recorded config hash.
    h01_row = next(row for row in rows if row.surface_id == "H01")
    assert h01_row.decision == "ADOPT"
    h01_change = {"max_subtasks": 1}
    assert canonical_hash({"task_decomposition": h01_change}) == h01_row.config_hash
    changes["task_decomposition"] = h01_change

    composed = full_config_from_harness2(parent, {**base, **changes})
    reimported = CandidateVersion(config=composed.to_payload())
    assert reimported.hash == composed.hash  # A04 on the composed explorer result
    assert composed.hash != h01_row.config_hash  # multi-surface composition
    assert set(composed.to_payload()) >= set(base)

    _record(
        "f11_reuse",
        {
            "adopt_fields": sorted(adopt_fields),
            "composed_hash": composed.hash,
            "reimport_hash": reimported.hash,
        },
    )


# --------------------------------------------------------------------------
# protected diff refusal at restore (candidate contract, offline side)
# --------------------------------------------------------------------------


def test_restore_refuses_protected_and_non_searchable_diffs() -> None:
    parent = CandidateVersion(config=dict(PARENT_CONFIG))
    with pytest.raises(ProposalRejected):
        full_config_from_harness2(parent, {**PARENT_CONFIG, "quality_floor": 0.1})
    with pytest.raises(ProposalRejected):
        full_config_from_harness2(parent, {**PARENT_CONFIG, "not_a_surface": 1})


# --------------------------------------------------------------------------
# real SDK: honest NOT_RUN record (skip != PASS)
# --------------------------------------------------------------------------


def test_real_sdk_workflow_is_recorded_not_run() -> None:
    assert REAL_SDK_STATUS == "NOT_RUN"
    assert REAL_SDK_REVISION == PINNED_REVISION
    assert "not executed" in REAL_SDK_INSTALL_COMMAND
    assert REAL_SDK_REASON  # non-empty justification

    catalog = yaml.safe_load(CATALOG_PATH.read_text())
    entry = next(a for a in catalog["candidates"] if a["id"] == "harness2")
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

    # no harness2 SDK module was imported anywhere in this run
    assert not any(
        name == "harness2" or name.startswith("harness2.") for name in sys.modules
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
