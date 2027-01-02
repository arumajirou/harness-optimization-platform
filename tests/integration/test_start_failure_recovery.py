"""A run that never started must stay restartable; an uncertain run must not."""

import pytest
from test_port_orchestration import _create, _runner

from optimizer_platform.bootstrap.fake_experiment import build_experiment_runner
from optimizer_platform.contracts.execution import ExecutionNotStarted
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore
from optimizer_platform.integrations.fakes import FakeOptimizerA, FakeRunner
from optimizer_platform.modules.experiments.domain import TrialError


class FlakyRunner(FakeRunner):
    """Refuse the first ``failures`` dispatches before anything is sent."""

    def __init__(self, failures, prepare_failures=0):
        super().__init__(default_result=_runner()._default_result)
        self.failures = failures
        self.prepare_failures = prepare_failures
        self.dispatches = []
        self.prepared = 0

    def prepare(self):
        self.prepared += 1
        if self.prepared <= self.prepare_failures:
            raise ExecutionNotStarted("connection refused")

    def run(self, request):
        self.dispatches.append(request)
        if len(self.dispatches) <= self.failures:
            raise ExecutionNotStarted("connection refused")
        return super().run(request)


def test_start_failure_is_retried_within_one_run(tmp_path):
    store = SqliteStore(tmp_path / "retry.sqlite")
    _create(store, "e")
    runner = FlakyRunner(failures=2)
    result = build_experiment_runner(store, "e", runner=runner).run("e")
    assert result.gate_status == "PASS"
    assert runner.prepared == 3
    assert len({request.idempotency_key for request in runner.dispatches}) == 1
    assert len(store.list_trials("e")) == 1
    budget = store.budget_snapshot("e")
    assert (budget["settled_total"], budget["open_total"]) == (500_000, 0)
    store.close()


@pytest.mark.parametrize("optimizer_enabled", [False, True])
def test_exhausted_start_failures_can_be_rerun_after_restart(
    tmp_path, optimizer_enabled
):
    db = tmp_path / "rerun.sqlite"
    store = SqliteStore(db)
    _create(store, "e", optimizer_enabled=optimizer_enabled)
    optimizer = FakeOptimizerA(options=[{"prompt_ref": "p-new"}], feedback=[1])
    runner = FlakyRunner(failures=99)
    failed = build_experiment_runner(
        store, "e", runner=runner, optimizer=optimizer
    ).run("e")
    assert failed.gate_status == "INCONCLUSIVE"
    assert failed.reasons == ("execution_not_started",)
    assert len(runner.dispatches) == 3
    assert store.list_trials("e")[0]["status"] == "START_FAILED"
    assert store.budget_snapshot("e")["open_total"] == 0
    kinds = [event["kind"] for event in store.list_events("e")]
    assert kinds.count("execution_start_failed") == 3
    store.close()

    reopened = SqliteStore(db)
    recovered = build_experiment_runner(reopened, "e", runner=_runner()).run("e")
    assert recovered.gate_status == "PASS"
    assert recovered.resumed
    assert recovered.candidate_hash == failed.candidate_hash
    trials = reopened.list_trials("e")
    assert [trial["status"] for trial in trials] == ["SUCCEEDED"]
    budget = reopened.budget_snapshot("e")
    assert (budget["settled_total"], budget["open_total"]) == (500_000, 0)
    reopened.close()


def test_prepare_failure_reserves_nothing_and_stays_runnable(tmp_path):
    store = SqliteStore(tmp_path / "prepare.sqlite")
    _create(store, "e")
    runner = FlakyRunner(failures=0, prepare_failures=1)
    application = build_experiment_runner(store, "e", runner=runner)
    failed = application.run("e")
    assert failed.reasons == ("execution_not_started",)
    assert runner.dispatches == []
    assert store.list_trials("e") == []
    assert store.budget_snapshot("e")["open_total"] == 0
    assert application.run("e").gate_status == "PASS"
    store.close()


def test_prepare_is_skipped_when_nothing_will_be_dispatched(tmp_path):
    store = SqliteStore(tmp_path / "done.sqlite")
    _create(store, "e")
    build_experiment_runner(store, "e", runner=_runner()).run("e")
    runner = FlakyRunner(failures=0, prepare_failures=99)
    assert (
        build_experiment_runner(store, "e", runner=runner).run("e").gate_status
        == "PASS"
    )
    assert runner.prepared == 0
    store.close()


def test_unclassified_failure_is_still_held_and_not_repeated(tmp_path):
    class BrokenRunner(FakeRunner):
        def run(self, request):
            self.call_count += 1
            raise ConnectionResetError("response lost")

    store = SqliteStore(tmp_path / "uncertain.sqlite")
    _create(store, "e")
    runner = BrokenRunner()
    application = build_experiment_runner(store, "e", runner=runner)
    assert "execution_uncertain" in application.run("e").reasons
    application.run("e")
    assert runner.call_count == 1
    assert store.list_trials("e")[0]["status"] == "EXECUTION_UNCERTAIN"
    assert store.budget_snapshot("e")["open_total"] == 1_000_000
    store.close()


def test_only_one_process_can_restart_a_failed_start(tmp_path):
    db = tmp_path / "cas.sqlite"
    store = SqliteStore(db)
    _create(store, "e")
    build_experiment_runner(store, "e", runner=FlakyRunner(failures=99)).run("e")
    trial_id = store.list_trials("e")[0]["trial_id"]
    other = SqliteStore(db)
    store.restart_trial(trial_id, 1_000_000)
    with pytest.raises(TrialError):
        other.restart_trial(trial_id, 1_000_000)
    assert store.budget_snapshot("e")["open_total"] == 1_000_000
    other.close()
    store.close()
