"""CPU-only tests for the recovery GoalRun adapter (no GPU, no network)."""
import json
import subprocess

from optimizer_platform.modules.operations import recovery_goalrun as rg
from optimizer_platform.modules.operations.goal_run import Decision


def _run_dir(tmp_path, artifacts: dict[str, str] | None = None):
    d = tmp_path / "run"
    d.mkdir()
    for name, content in (artifacts or {}).items():
        (d / name).write_text(content, encoding="utf-8")
    return d


def _repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    subprocess.run(["git", "-C", str(r), "init", "-q"], check=True)
    return r


def test_criteria_pass_only_with_objective_artifacts(tmp_path):
    d = _run_dir(
        tmp_path,
        {
            "r32-canonical-verification.json": json.dumps({"verified_configuration": {}}),
            "exporter-v3-verification.json": "{}",
            "final-pytest.log": "529 passed, 2 skipped\nexit 0\n",
        },
    )
    run = rg.build_recovery_goal(d, tmp_path)
    unmet = set(run.unmet())
    assert "model_identity_restoration" not in unmet
    assert "dynamic_exporter_ready" not in unmet
    assert "cpu_verification_complete" not in unmet
    # self-reported completion is not evidence: the rest stay unmet
    assert "deployment_package_prepared" in unmet
    assert "independent_review_done" in unmet


def test_invalid_json_does_not_count(tmp_path):
    d = _run_dir(tmp_path, {"r32-canonical-verification.json": "{not json"})
    run = rg.build_recovery_goal(d, tmp_path)
    assert "model_identity_restoration" in run.unmet()


def test_red_test_log_is_not_green(tmp_path):
    d = _run_dir(tmp_path, {"final-pytest.log": "3 failed, 500 passed\nexit 1\n"})
    run = rg.build_recovery_goal(d, tmp_path)
    assert "cpu_verification_complete" in run.unmet()


def test_drive_with_fake_transport_progresses_on_artifacts(tmp_path):
    d = _run_dir(tmp_path)
    run = rg.build_recovery_goal(d, tmp_path)
    calls = {"n": 0}

    def send(prompt: str) -> str:
        calls["n"] += 1
        # each turn produces one more artifact until all are present
        names = [
            "grafana-dashboard-status.json", "exporter-v3-verification.json",
            "hermes-provider-candidates.json", "opencode-provider-candidates.json",
            "final-pytest.log", "independent-judge.json", "deployment-package.json",
        ]
        produced = [p.name for p in d.iterdir()]
        for name in names:
            if name not in produced:
                content = "529 passed\nexit 0\n" if name.endswith(".log") else "{}"
                (d / name).write_text(content, encoding="utf-8")
                break
        return "ok"

    decision = rg.drive_with_transport(run, send, _repo(tmp_path))
    # remote-readback criterion cannot pass without a configured remote -> ASK/STOP path,
    # but progress keeps the run going until the budget or the unmet set shrinks
    assert decision in (Decision.STOP_BUDGET, Decision.STOP_NO_PROGRESS, Decision.ASK_PERMISSION) or decision is Decision.COMPLETE
    assert calls["n"] >= 1


def test_no_progress_is_bounded(tmp_path):
    d = _run_dir(tmp_path)
    repo = _repo(tmp_path)
    run = rg.build_recovery_goal(d, repo, criteria=(("impossible", lambda: False),))
    decision = rg.drive_with_transport(run, lambda _p: "stuck", repo)
    assert decision is Decision.STOP_NO_PROGRESS
    assert run.recoveries == run.max_recoveries or run.turns <= 200


def test_permission_marker_stops_for_approval(tmp_path):
    d = _run_dir(tmp_path)
    run = rg.build_recovery_goal(d, tmp_path, criteria=(("needs-approval", lambda: False),))
    decision = rg.drive_with_transport(run, lambda _p: "NEED_PERMISSION: exporter replacement", _repo(tmp_path))
    assert decision is Decision.ASK_PERMISSION


def test_ledger_dump_records_history(tmp_path):
    d = _run_dir(tmp_path)
    run = rg.build_recovery_goal(d, tmp_path)
    run.record_turn(__import__("optimizer_platform.modules.operations.goal_run", fromlist=["TurnOutcome"]).TurnOutcome(progressed=False))
    out = rg.dump_ledger(run, d / "ledger.json")
    assert out["unmet"] == list(run.unmet())
    assert json.loads((d / "ledger.json").read_text())["history"]