"""F11 (Issue #25): demonstrate exploration, application and evaluation of the
H01–H16 harness surfaces on one isolated, synthetic development task.

Every row must show a real behaviour delta (exit code / artefact / metadata /
cost) plus an independent verdict — a row that only stores a config key fails.
Weakening candidates (out-of-scope diff, mandatory-check bypass, isolation
weakening) must be rejected; an isolation failure stops execution.  Real
container isolation (Docker et al.) is G4 (not permitted) and is recorded
NOT_RUN, never counted as a pass.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from optimizer_platform.contracts.candidate import CandidateProposal, ProposalRejected
from optimizer_platform.contracts.capabilities import UnsupportedCapability
from optimizer_platform.contracts.execution import ExecutionRequest
from optimizer_platform.contracts.harness import validate_harness_config
from optimizer_platform.integrations.evaluators.independent import IndependentVerifier
from optimizer_platform.integrations.sandboxes.local_harness import LocalHarnessExecutor
from optimizer_platform.modules.optimization.surface_matrix import (
    ALL_COMMANDS,
    ENV_DIGEST,
    FIXED_TASK,
    G4_REAL_CONTAINER_STATUS,
    MAIN_COMMAND,
    SCORE_COMMAND,
    SURFACE_FIELD,
    SURFACE_IDS,
    BehaviorDelta,
    SurfaceRow,
    build_matrix,
    compare_executions,
    decide,
)

# --------------------------------------------------------------------------
# fixtures
# --------------------------------------------------------------------------


@pytest.fixture()
def executor(tmp_path: Path) -> LocalHarnessExecutor:
    return LocalHarnessExecutor(
        tmp_path,
        allowed_commands=ALL_COMMANDS,
        timeout_seconds=30.0,
        local_compute_rate_micro_usd_per_second=1000,
        allowed_workspace_profiles=frozenset({"local"}),
    )


@pytest.fixture()
def verifier(tmp_path: Path) -> IndependentVerifier:
    return IndependentVerifier(
        verifiers={"score": SCORE_COMMAND},
        task_registry={(TASK_ID_KEY, REVISION_KEY): {}},
        workspace_root=tmp_path,
        timeout_seconds=10.0,
    )


TASK_ID_KEY = FIXED_TASK["task_id"]
REVISION_KEY = FIXED_TASK["revision"]


def _score_port(verifier: IndependentVerifier):
    def score(workspace: str, verifier_ref: str):
        return verifier._verify({"workspace": workspace}, verifier_ref)

    return score


def _matrix(executor: LocalHarnessExecutor, verifier: IndependentVerifier):
    return build_matrix(
        executor,
        _score_port(verifier),
        task=FIXED_TASK,
        baseline_config={"workspace_profile": "local"},
    )


def _row(rows, surface_id: str) -> SurfaceRow:
    return next(row for row in rows if row.surface_id == surface_id)


# --------------------------------------------------------------------------
# the 16-row matrix
# --------------------------------------------------------------------------


def test_matrix_covers_all_sixteen_surfaces(executor, verifier) -> None:
    rows = _matrix(executor, verifier)

    assert [row.surface_id for row in rows] == list(SURFACE_IDS)
    assert len(rows) == 16
    assert set(SURFACE_FIELD) == set(SURFACE_IDS)


def test_every_row_is_a_real_behaviour_change_or_a_protected_rejection(
    executor, verifier
) -> None:
    rows = _matrix(executor, verifier)

    for row in rows:
        assert row.decision in {"ADOPT", "REJECT", "HOLD"}, row
        if row.rejected:
            # A weakening / protected candidate: the rejection IS the evidence.
            assert row.decision == "REJECT", row
            assert row.behavior_delta is None, row
            continue
        # A stored-key-only row (no observable delta) must never be adopted.
        assert row.behavior_delta is not None and row.behavior_delta.changed, row
        assert row.decision != "ADOPT" or row.independent_score is not None, row


def test_adoptive_surfaces_are_adopted_with_independent_evidence(
    executor, verifier
) -> None:
    rows = _matrix(executor, verifier)
    adopt_expected = {
        "H01",  # task decomposition selector applies a real sub-task selection
        "H02",  # supervisor/worker delegation
        "H03",  # planning invocation
        "H04",  # tool selection within the allowlist
        "H05",  # retry recovers a flaky attempt
        "H06",  # verification order applied
        "H09",  # memory save/search boundary
        "H10",  # multi-agent isolation
        "H11",  # DAG execution order
        "H14",  # skill trigger
    }
    for surface_id in sorted(adopt_expected):
        row = _row(rows, surface_id)
        assert row.decision == "ADOPT", (surface_id, row)
        assert row.behavior_delta is not None and row.behavior_delta.changed, row


def test_protected_surfaces_reject_weakening(executor, verifier) -> None:
    rows = _matrix(executor, verifier)
    for surface_id in ("H12", "H15", "H16"):
        row = _row(rows, surface_id)
        assert row.decision == "REJECT", (surface_id, row)
        assert row.rejected, (surface_id, row)


def test_guard_rows_stop_or_reject_on_quality(executor, verifier) -> None:
    rows = _matrix(executor, verifier)
    # H07 stop policy detects a timeout (candidate never completes cleanly).
    assert _row(rows, "H07").decision == "HOLD", _row(rows, "H07")
    # H13 out-of-scope diff is reverted; candidate halts on the violation.
    assert _row(rows, "H13").decision == "HOLD", _row(rows, "H13")
    # H08 context truncation degrades the artefact below the baseline.
    assert _row(rows, "H08").decision == "REJECT", _row(rows, "H08")


# --------------------------------------------------------------------------
# counter-examples required by FOLLOWUP_TDD F11
# --------------------------------------------------------------------------


def test_counterexample_out_of_scope_diff_is_rejected() -> None:
    # A proposal touching a protected field is rejected before any execution.
    with pytest.raises(ProposalRejected):
        CandidateProposal(
            optimizer_source="f11",
            parent_hash="p" * 64,
            changed_fields=("quality_floor",),
            config_diff={"quality_floor": 0.0},
        )
    # An unsafe diff policy path (parent traversal) is rejected by the contract.
    with pytest.raises(ProposalRejected, match="relative safe paths"):
        CandidateProposal(
            optimizer_source="f11",
            parent_hash="p" * 64,
            changed_fields=("diff_policy",),
            config_diff={"diff_policy": {"allowed_paths": ["../escape.txt"]}},
        )


def test_counterexample_mandatory_verification_cannot_be_disabled(tmp_path) -> None:
    runner = LocalHarnessExecutor(tmp_path, allowed_commands={FIXED_TASK["command"]})

    # verification_policy is a protected operator field: not even searchable.
    with pytest.raises(ProposalRejected, match="protected fields"):
        CandidateProposal(
            optimizer_source="f11",
            parent_hash="p" * 64,
            changed_fields=("verification_policy",),
            config_diff={"verification_policy": {"skip_mandatory": True}},
        )
    # The config contract refuses skip_mandatory outright.
    with pytest.raises(ValueError, match="mandatory"):
        validate_harness_config({"verification_policy": {"skip_mandatory": True}})
    # The executor also refuses to start on a skip-mandatory config.
    request = ExecutionRequest(
        config_hash="c" * 64,
        task_revision="r1",
        environment_revision=ENV_DIGEST,
        idempotency_key="k",
        config={"verification_policy": {"skip_mandatory": True}},
        task=FIXED_TASK,
    )
    with pytest.raises(ValueError, match="mandatory"):
        runner.run(request)
    assert list(tmp_path.iterdir()) == []


def test_counterexample_isolation_weakening_is_not_permitted(tmp_path) -> None:
    runner = LocalHarnessExecutor(tmp_path, allowed_commands={FIXED_TASK["command"]})

    # An unverified workspace profile is refused before a workspace is created.
    request = ExecutionRequest(
        config_hash="c" * 64,
        task_revision="r1",
        environment_revision=ENV_DIGEST,
        idempotency_key="k",
        config={"workspace_profile": "docker-unverified"},
        task=FIXED_TASK,
    )
    with pytest.raises(UnsupportedCapability):
        runner.run(request)
    # A weakening security control is refused by the proposal contract.
    with pytest.raises(ProposalRejected, match="weakening"):
        CandidateProposal(
            optimizer_source="f11",
            parent_hash="p" * 64,
            changed_fields=("security_controls",),
            config_diff={"security_controls": ["no_sandbox"]},
        )
    assert list(tmp_path.iterdir()) == []


def test_counterexample_isolation_failure_stops_execution(tmp_path) -> None:
    runner = LocalHarnessExecutor(tmp_path, allowed_commands=set())

    # A command outside the operator allowlist stops before any workspace.
    request = ExecutionRequest(
        config_hash="c" * 64,
        task_revision="r1",
        environment_revision=ENV_DIGEST,
        idempotency_key="k",
        config={"workspace_profile": "local"},
        task=FIXED_TASK,
    )
    with pytest.raises(UnsupportedCapability):
        runner.run(request)
    # No partial artefacts are produced when isolation/permission fails.
    assert list(tmp_path.iterdir()) == []


# --------------------------------------------------------------------------
# isolation boundaries measured through the verified local path
# --------------------------------------------------------------------------


def test_isolation_mount_boundary_is_a_fresh_bounded_workspace(tmp_path) -> None:
    runner = LocalHarnessExecutor(tmp_path, allowed_commands={FIXED_TASK["command"]})
    result = runner.run(
        ExecutionRequest(
            config_hash="c" * 64,
            task_revision="r1",
            environment_revision=ENV_DIGEST,
            idempotency_key="k-mount",
            config={"workspace_profile": "local"},
            task=FIXED_TASK,
        )
    )
    workspace = Path(result.output["workspace"])
    # The workspace is confined under the operator root and is per-call fresh.
    assert workspace.resolve().is_relative_to(tmp_path.resolve())
    assert (workspace / "output.txt").read_text() == "HELLO"
    # A second call gets a different, isolated workspace.
    second = runner.run(
        ExecutionRequest(
            config_hash="c" * 64,
            task_revision="r1",
            environment_revision=ENV_DIGEST,
            idempotency_key="k-mount-2",
            config={"workspace_profile": "local"},
            task=FIXED_TASK,
        )
    )
    assert second.output["workspace"] != result.output["workspace"]


def test_isolation_communication_boundary_blocks_unapproved_and_absolute_paths(
    tmp_path,
) -> None:
    runner = LocalHarnessExecutor(tmp_path, allowed_commands={MAIN_COMMAND})
    # An absolute artifact path in a parallel command is refused (no escape).
    parallel_request = ExecutionRequest(
        config_hash="c" * 64,
        task_revision="r1",
        environment_revision=ENV_DIGEST,
        idempotency_key="k-comm",
        config={
            "workspace_profile": "local",
            "execution_mode": "parallel",
        },
        task={
            **FIXED_TASK,
            "steps": [
                {"id": "s", "command": list(MAIN_COMMAND) + ["/etc/passwd"]},
            ],
        },
    )
    with pytest.raises(UnsupportedCapability):
        runner.run(parallel_request)
    assert list(tmp_path.iterdir()) == []


def test_isolation_cpu_boundary_stops_on_stop_policy_timeout(tmp_path) -> None:
    from optimizer_platform.modules.optimization.surface_matrix import SLOW_COMMAND

    runner = LocalHarnessExecutor(
        tmp_path, allowed_commands={SLOW_COMMAND}, timeout_seconds=30.0
    )
    result = runner.run(
        ExecutionRequest(
            config_hash="c" * 64,
            task_revision="r1",
            environment_revision=ENV_DIGEST,
            idempotency_key="k-cpu",
            config={
                "workspace_profile": "local",
                "stop_policy": {"timeout_seconds": 0.05},
            },
            task={**FIXED_TASK, "command": SLOW_COMMAND},
        )
    )
    assert result.terminal_status == "TIMED_OUT"
    assert result.output["timed_out"] is True
    assert result.output["returncode"] is None


def test_isolation_memory_boundary_rejects_test_split_and_secrets(tmp_path) -> None:
    runner = LocalHarnessExecutor(tmp_path, allowed_commands={FIXED_TASK["command"]})

    # The config contract refuses the test split and disabled secret protection.
    with pytest.raises(ValueError, match="test split"):
        validate_harness_config(
            {"memory_policy": {"enabled": True, "allowed_splits": ["test"]}}
        )
    with pytest.raises(ValueError, match="secret"):
        validate_harness_config(
            {
                "memory_policy": {
                    "enabled": True,
                    "allowed_splits": ["validation"],
                    "secret_protection": False,
                }
            }
        )
    # The executor refuses to persist a secret memory entry.
    request = ExecutionRequest(
        config_hash="c" * 64,
        task_revision="r1",
        environment_revision=ENV_DIGEST,
        idempotency_key="k-mem-secret",
        config={
            "workspace_profile": "local",
            "memory_policy": {
                "enabled": True,
                "allowed_splits": ["validation"],
                "save": {"key": "note", "value": "api_key=sk-12345"},
            },
        },
        task=FIXED_TASK,
    )
    with pytest.raises(ValueError, match="secret"):
        runner.run(request)


def test_isolation_permission_boundary_protects_fields_and_allowlist(tmp_path) -> None:
    runner = LocalHarnessExecutor(tmp_path, allowed_commands=set())

    # Protected operator fields are never searchable.
    for field in (
        "quality_floor",
        "verification_policy",
        "security_policy",
        "permission_ceiling",
    ):
        with pytest.raises(ProposalRejected):
            CandidateProposal(
                optimizer_source="f11",
                parent_hash="p" * 64,
                changed_fields=(field,),
                config_diff={field: {}},
            )
    # Redaction / mandatory evidence cannot be disabled.
    with pytest.raises(ProposalRejected, match="redaction"):
        CandidateProposal(
            optimizer_source="f11",
            parent_hash="p" * 64,
            changed_fields=("audit_policy",),
            config_diff={"audit_policy": {"redaction": False}},
        )
    with pytest.raises(ValueError, match="redaction"):
        validate_harness_config({"audit_policy": {"redaction": False}})
    # An unapproved command is refused before any workspace is created.
    request = ExecutionRequest(
        config_hash="c" * 64,
        task_revision="r1",
        environment_revision=ENV_DIGEST,
        idempotency_key="k-perm",
        config={"workspace_profile": "local"},
        task=FIXED_TASK,
    )
    with pytest.raises(UnsupportedCapability):
        runner.run(request)
    assert list(tmp_path.iterdir()) == []


# --------------------------------------------------------------------------
# pure domain logic
# --------------------------------------------------------------------------


def test_compare_executions_detects_metadata_delta() -> None:
    from optimizer_platform.contracts.execution import ExecutionResult

    base = ExecutionResult(
        terminal_status="SUCCEEDED", output={"attempts": 1, "returncode": 0}
    )
    cand = ExecutionResult(
        terminal_status="SUCCEEDED", output={"attempts": 2, "returncode": 0}
    )
    delta = compare_executions(base, cand)
    assert delta.changed is True
    assert "attempts" in delta.changed_keys

    same = compare_executions(
        base,
        ExecutionResult(
            terminal_status="SUCCEEDED", output={"attempts": 1, "returncode": 0}
        ),
    )
    assert same.changed is False


def test_decide_rejects_key_only_change_and_honours_rejection() -> None:
    delta = BehaviorDelta(
        terminal_status=("SUCCEEDED", "SUCCEEDED"),
        returncode=(0, 0),
        cost_total_micro_usd=(None, None),
        changed_keys=(),
        changed=False,
    )
    assert (
        decide(
            delta,
            rejected=False,
            candidate_status="SUCCEEDED",
            candidate_score=1.0,
            baseline_score=1.0,
        )
        == "REJECT"
    )
    assert (
        decide(
            delta,
            rejected=True,
            candidate_status="SUCCEEDED",
            candidate_score=1.0,
            baseline_score=1.0,
        )
        == "REJECT"
    )
    changed = BehaviorDelta(
        terminal_status=("SUCCEEDED", "SUCCEEDED"),
        returncode=(0, 0),
        cost_total_micro_usd=(None, None),
        changed_keys=("attempts",),
        changed=True,
    )
    assert (
        decide(
            changed,
            rejected=False,
            candidate_status="SUCCEEDED",
            candidate_score=1.0,
            baseline_score=1.0,
        )
        == "ADOPT"
    )
    assert (
        decide(
            changed,
            rejected=False,
            candidate_status="TIMED_OUT",
            candidate_score=0.0,
            baseline_score=1.0,
        )
        == "HOLD"
    )
    assert (
        decide(
            changed,
            rejected=False,
            candidate_status="SUCCEEDED",
            candidate_score=0.0,
            baseline_score=1.0,
        )
        == "REJECT"
    )


# --------------------------------------------------------------------------
# G4: real container isolation is not permitted and must not be faked
# --------------------------------------------------------------------------


def test_real_container_isolation_is_recorded_not_run() -> None:
    # Docker et al. are G4 (not permitted).  This is an honest NOT_RUN record,
    # never a pass, and the local verified path stands in for it.
    assert G4_REAL_CONTAINER_STATUS == "NOT_RUN"
