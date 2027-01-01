"""AS02 domain models: DAG validation, state transitions, budgets, duplicates."""

import pytest

from optimizer_platform.modules.pipeline.models import (
    DagError,
    FailureSignature,
    ResourceBudget,
    Run,
    Task,
    TaskState,
    transition,
    validate_dag,
)


def task(tid: str, deps=(), **kw) -> Task:
    return Task(id=tid, deps=tuple(deps), **kw)


def run_of(*tasks: Task) -> Run:
    return Run(run_id="r1", base_sha="88bdf80", tasks={t.id: t for t in tasks})


# --- ResourceBudget invariants (CPU<=8, GPU<=1, writer<=1) ---


def test_budget_accepts_limits():
    b = ResourceBudget(cpu=8, gpu=1, writer=1)
    assert (b.cpu, b.gpu, b.writer) == (8, 1, 1)


@pytest.mark.parametrize("cpu,gpu,writer", [(9, 1, 1), (8, 2, 1), (8, 1, 2), (0, 1, 1)])
def test_budget_rejects_out_of_range(cpu, gpu, writer):
    with pytest.raises(ValueError):
        ResourceBudget(cpu=cpu, gpu=gpu, writer=writer)


# --- DAG validation: cycles and missing dependencies ---


def test_validate_dag_accepts_linear():
    r = run_of(task("a"), task("b", ("a",)), task("c", ("a", "b")))
    validate_dag(r)


def test_cycle_is_rejected():
    with pytest.raises(DagError):
        run_of(task("a", ("b",)), task("b", ("a",)))


def test_missing_dependency_is_rejected():
    with pytest.raises(DagError):
        run_of(task("a", ("ghost",)))


def test_duplicate_task_ids_are_rejected():
    with pytest.raises(DagError):
        Run(run_id="r", base_sha="s", tasks={"a": task("a"), "a2": task("a")})


# --- State transitions ---


def test_legal_path_to_success():
    t = task("a")
    t = transition(t, TaskState.READY)
    t = transition(t, TaskState.RUNNING)
    t = transition(t, TaskState.VERIFYING)
    t = transition(t, TaskState.SUCCEEDED)
    assert t.state is TaskState.SUCCEEDED


def test_retry_wait_only_within_budget():
    t = task("a")
    t = transition(t, TaskState.READY)
    t = transition(t, TaskState.RUNNING)
    t = transition(t, TaskState.RETRY_WAIT, attempt=1, max_attempts=5)
    assert t.state is TaskState.RETRY_WAIT
    t = transition(t, TaskState.READY)  # within budget
    assert t.state is TaskState.READY


def test_retry_over_budget_is_rejected():
    t = task("a")
    t = transition(t, TaskState.READY)
    t = transition(t, TaskState.RUNNING)
    t = transition(t, TaskState.RETRY_WAIT, attempt=5, max_attempts=5)
    with pytest.raises(DagError):
        transition(t, TaskState.READY)  # budget exhausted: no unauthorised re-run


def test_terminal_states_are_final():
    for state in (TaskState.SUCCEEDED, TaskState.CANCELLED, TaskState.BLOCKED):
        t = task("a", state=state)
        with pytest.raises(DagError):
            transition(t, TaskState.RUNNING)


def test_illegal_transition_is_rejected():
    t = task("a")  # PENDING
    with pytest.raises(DagError):
        transition(t, TaskState.SUCCEEDED)


# --- Failure signature (identical-failure detection input) ---


def test_failure_signature_stable_and_distinct():
    s1 = FailureSignature.of("shell", RuntimeError("boom token=x"), {"command": "ls"})
    s2 = FailureSignature.of("shell", RuntimeError("boom token=y"), {"command": "ls"})
    s3 = FailureSignature.of("shell", RuntimeError("boom"), {"command": "cat"})
    assert s1.normalized == s2.normalized  # both secret values redact identically
    assert s3.key != s1.key
    # secrets must not leak into the signature text
    assert "token=" not in s1.normalized and "x" not in s1.normalized.split("boom")[-1]


# --- Run construction validates the DAG ---


def test_run_validates_dag_on_construction():
    with pytest.raises(DagError):
        run_of(task("a", ("b",)), task("b", ("a",)))
