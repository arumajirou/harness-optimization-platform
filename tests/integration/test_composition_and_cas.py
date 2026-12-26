import threading

import pytest

from optimizer_platform.bootstrap.fake_experiment import build_experiment_runner
from optimizer_platform.contracts.candidate import CandidateVersion
from optimizer_platform.contracts.evaluation import EvaluationReport
from optimizer_platform.contracts.execution import CostBreakdown, ExecutionResult
from optimizer_platform.integrations.fakes import FakeOptimizerA, FakeOptimizerB, FakeRunner
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore
from optimizer_platform.modules.evaluation.domain import PairedEvaluator
from optimizer_platform.modules.experiments.domain import BudgetError
from optimizer_platform.modules.optimization.application import ComposedOptimizer
from optimizer_platform.modules.registry.domain import PromotionConflict
from test_port_orchestration import _create, _runner


def test_composed_candidate_is_the_evaluated_and_promoted_hash(tmp_path):
    store = SqliteStore(tmp_path / "composed.sqlite")
    _create(store, "e", optimizer_enabled=True)
    optimizer = ComposedOptimizer([
        FakeOptimizerA(options=[{"prompt_ref": "p-final"}], feedback=[1]),
        FakeOptimizerB(options=[{"reasoning_policy": {"budget": 4}}], feedback=[1]),
    ])
    runner = _runner()
    result = build_experiment_runner(store, "e", runner=runner, optimizer=optimizer).run("e")
    assert result.gate_status == "PASS"
    final = store.get_candidate_version(result.candidate_hash)
    assert final.to_payload()["prompt_ref"] == "p-final"
    assert final.to_payload()["reasoning_policy"]["budget"] == 4
    assert runner.calls[0].config_hash == final.hash
    assert store.active() == final.hash
    store.close()


def test_uncertain_composed_run_uses_final_candidate_hash(tmp_path):
    store = SqliteStore(tmp_path / "uncertain-composed.sqlite")
    _create(store, "e", optimizer_enabled=True)
    optimizer = FakeOptimizerA(options=[{"prompt_ref": "p-final"}], feedback=[1])
    runner = FakeRunner(default_result=ExecutionResult(
        terminal_status="FAILED",
        execution_state="UNCERTAIN",
        billing_state="UNKNOWN",
        cost_breakdown=CostBreakdown(target_agent=None),
    ))
    result = build_experiment_runner(store, "e", runner=runner, optimizer=optimizer).run("e")
    assert result.gate_status == "INCONCLUSIVE"
    assert result.candidate_hash != store.get_experiment("e")["candidate_hash"]
    store.close()


def test_sqlite_concurrent_promotion_has_one_winner(tmp_path):
    db = tmp_path / "cas.sqlite"
    first = SqliteStore(db)
    second = SqliteStore(db)
    one = CandidateVersion(config={"model_ref": "one"})
    two = CandidateVersion(config={"model_ref": "two"})
    first.register(one)
    first.register(two)
    first.save_evaluation(
        "cas",
        one.hash,
        EvaluationReport(
            gate_status="PASS",
            candidate_hash=one.hash,
            evidence_id="evidence-one",
            task_revision="r1",
            environment_revision="env-1",
        ),
    )
    first.save_evaluation(
        "cas",
        two.hash,
        EvaluationReport(
            gate_status="PASS",
            candidate_hash=two.hash,
            evidence_id="evidence-two",
            task_revision="r1",
            environment_revision="env-1",
        ),
    )
    errors = []

    def promote(store, version):
        try:
            store.promote(version.hash, version.hash, 0)
        except PromotionConflict as exc:
            errors.append(exc)

    threads = [threading.Thread(target=promote, args=(store, version)) for store, version in ((first, one), (second, two))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(errors) == 1
    assert first.load_deployment().generation == 1
    first.close()
    second.close()
