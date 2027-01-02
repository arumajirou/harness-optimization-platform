"""P07 DAG orchestration controls d01..d08 (pure planner + injected runner)."""

from __future__ import annotations

import pytest

from optimizer_platform.modules.orchestration.dag import (
    DagCycleError,
    DagTask,
    Orchestrator,
    build_waves,
    plan,
)


def _dag() -> list[DagTask]:
    return [
        DagTask("a", deps=(), writer="w1"),
        DagTask("b", deps=(), writer="w2"),
        DagTask("c", deps=("a",), writer="w3"),
        DagTask("d", deps=("a", "b"), writer="w1"),
    ]


# d01 topological order: dependencies always precede dependents.
def test_d01_topological_order() -> None:
    waves = build_waves(_dag())
    flat = [task for wave in waves for task in wave]
    assert flat.index("a") < flat.index("c")
    assert flat.index("a") < flat.index("d")
    assert flat.index("b") < flat.index("d")


# d02 independent tasks share a wave (parallelism actually happens).
def test_d02_parallel_waves() -> None:
    waves = build_waves(_dag(), max_parallel=4)
    assert len(waves) == 2  # {a,b}, {c,d}
    assert {"a", "b"} <= set(waves[0])
    assert sum(len(w) for w in waves) == 4


# d03 shared-writer exclusion: same writer never in one wave.
def test_d03_shared_writer_exclusion() -> None:
    waves = build_waves(_dag(), max_parallel=8)
    for wave in waves:
        writers = [task.writer for task in _lookup(_dag(), wave)]
        assert len(writers) == len(set(writers))


def _lookup(dag, ids):
    by_id = {task.id: task for task in dag}
    return [by_id[i] for i in ids]


# d04 cancellation stops scheduling dependents of a cancelled task.
def test_d04_cancellation() -> None:
    executed: list[str] = []

    def runner(task: DagTask) -> None:
        executed.append(task.id)

    orch = Orchestrator(runner)
    orch.cancel("a")
    orch.execute(_dag())
    assert "a" not in executed
    assert "c" not in executed  # dependent of cancelled a
    assert "d" not in executed


# d05 retry control: bounded retries, then terminal failure.
def test_d05_retry_control() -> None:
    calls: dict[str, int] = {}

    def flaky(task: DagTask) -> None:
        calls[task.id] = calls.get(task.id, 0) + 1
        raise RuntimeError("boom")

    orch = Orchestrator(flaky, max_retries=2)
    result = orch.execute([DagTask("x", deps=())])
    assert calls["x"] == 3  # initial + 2 retries
    assert result.failed("x") is True

    ok = Orchestrator(lambda task: None, max_retries=5)
    assert ok.execute([DagTask("y", deps=())]).failed("y") is False


# d06 execution order respects dependencies in the runner log.
def test_d06_dependency_order() -> None:
    order: list[str] = []

    def runner(task: DagTask) -> None:
        order.append(task.id)

    Orchestrator(runner).execute(_dag())
    assert order.index("a") < order.index("c")
    assert order.index("b") < order.index("d")


# d07 cycles are rejected.
def test_d07_cycle_rejected() -> None:
    with pytest.raises(DagCycleError):
        build_waves([DagTask("p", deps=("q",)), DagTask("q", deps=("p",))])


# d08 determinism: same input yields identical wave plan.
def test_d08_determinism() -> None:
    first = plan(_dag(), max_parallel=2)
    second = plan(_dag(), max_parallel=2)
    assert first == second