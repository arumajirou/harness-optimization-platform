"""CPU-only tests for the hardened recovery GoalRun adapter (v5.0 §3.7 negative controls)."""
import json
import subprocess

import pytest

from optimizer_platform.modules.operations import recovery_goalrun as rg
from optimizer_platform.modules.operations.goal_run import Decision, TurnOutcome

pytestmark = pytest.mark.unit


@pytest.fixture()
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    subprocess.run(["git", "-C", str(r), "init", "-q"], check=True)
    (r / "f.txt").write_text("base", encoding="utf-8")
    subprocess.run(["git", "-C", str(r), "add", "f.txt"], check=True)
    subprocess.run(["git", "-C", str(r), "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-qm", "base"], check=True)
    return r


def _ctx(tmp_path, repo):
    d = tmp_path / "run"
    d.mkdir(exist_ok=True)
    return rg.RecoveryContext(run_dir=d, repo_root=repo), d


def _head(repo):
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.strip()


def test_nonempty_but_invalid_json_never_passes(tmp_path, repo):
    _, d = _ctx(tmp_path, repo)
    check = rg.json_criterion("a.json", d, ["uid"])
    (d / "a.json").write_text("{}\n", encoding="utf-8")
    assert check() is False  # nonempty, missing required fields
    (d / "a.json").write_text('{"uid": "x", "status": "failed"}\n', encoding="utf-8")
    assert check() is False  # failed report rejected
    (d / "a.json").write_text('{"uid": "x", "status": "ok"}\n', encoding="utf-8")
    assert check() is True


def test_red_test_log_never_passes(tmp_path, repo):
    _, d = _ctx(tmp_path, repo)
    check = rg.exit_log_criterion("t.log", d)
    (d / "t.log").write_text("3 failed, 500 passed\nexit 1\n", encoding="utf-8")
    assert check() is False
    (d / "t.log").write_text("536 passed, 2 skipped\nexit 0\n", encoding="utf-8")
    assert check() is True


def test_sha_criterion_uses_ancestry_not_numeric_order(tmp_path, repo):
    _, d = _ctx(tmp_path, repo)
    ancestor = _head(repo)
    check = rg.sha_ancestor_criterion("REC", ancestor, d, repo)
    # fake/unknown SHA rejected
    (d / "REC").write_text("f" * 40 + "\n", encoding="utf-8")
    assert check() is False
    (d / "REC").write_text("zzz\n", encoding="utf-8")
    assert check() is False
    # descendant commit accepted
    (repo / "g.txt").write_text("more", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "g.txt"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-qm", "child"], check=True)
    (d / "REC").write_text(_head(repo) + "\n", encoding="utf-8")
    assert check() is True
    # unrelated ancestor rejected
    other = rg.sha_ancestor_criterion("REC", "a" * 40, d, repo)
    assert other() is False


def test_no_global_context_between_runs(tmp_path, repo):
    c1, d1 = _ctx(tmp_path, repo)
    d2 = tmp_path / "run2"
    d2.mkdir()
    c2 = rg.RecoveryContext(run_dir=d2, repo_root=repo)
    (d1 / "a.json").write_text('{"uid": "x", "verified": true}', encoding="utf-8")
    assert rg.json_criterion("a.json", c1.run_dir, ["uid"])() is True
    assert rg.json_criterion("a.json", c2.run_dir, ["uid"])() is False  # no cross-run contamination


def test_progress_fingerprint_ignores_cosmetics(tmp_path, repo):
    ctx, d = _ctx(tmp_path, repo)
    f1 = ctx.fingerprint()
    (d / "note.txt").write_text("agent status message", encoding="utf-8")  # untracked non-json
    assert ctx.fingerprint() == f1  # cosmetic/agent-message change is not progress
    (d / "ev.json").write_text('{"v": 1}', encoding="utf-8")
    assert ctx.fingerprint() != f1  # verified artifact content digest counts


def test_checkpoint_persists_resumable_state(tmp_path, repo):
    ctx, d = _ctx(tmp_path, repo)
    ctx.completed.add("residency_enforcement")
    ctx.blocked["exporter_replacement"] = "approval_required"
    ctx.retries["cpu_suite"] = 1
    run = rg.build_recovery_goal(ctx, criteria=(("x", lambda: False),))
    run.record_turn(TurnOutcome(progressed=False))
    ledger = rg.dump_checkpoint(run, ctx, d / "ck.json")
    assert ledger["completed"] == ["residency_enforcement"]
    assert ledger["blocked"]["exporter_replacement"] == "approval_required"
    assert ledger["unmet"] == ["x"]
    assert json.loads((d / "ck.json").read_text())["history"]


def test_drive_fake_transport_progresses_then_completes(tmp_path, repo):
    ctx, d = _ctx(tmp_path, repo)
    (d / "x.json").write_text('{"v": 1, "status": "ok"}', encoding="utf-8")
    run = rg.build_recovery_goal(ctx, criteria=(("needs-artifact",
                                                 rg.json_criterion("x.json", d, ["v", "extra"])),))

    def send(_prompt: str) -> str:
        data = json.loads((d / "x.json").read_text())
        data["extra"] = True
        (d / "x.json").write_text(json.dumps(data), encoding="utf-8")
        return "ok"

    assert rg.drive_with_transport(run, send, ctx.fingerprint) is Decision.COMPLETE
    assert run.unmet() == ()


def test_no_progress_stops_within_budget(tmp_path, repo):
    ctx, _d = _ctx(tmp_path, repo)
    run = rg.build_recovery_goal(ctx, criteria=(("stuck", lambda: False),))
    decision = rg.drive_with_transport(run, lambda _p: "stuck", ctx.fingerprint)
    assert decision is Decision.STOP_NO_PROGRESS
    assert run.no_progress >= run.max_no_progress


def test_missing_status_is_not_success(tmp_path, repo):
    _, d = _ctx(tmp_path, repo)
    check = rg.json_criterion("a.json", d, ["uid"])
    (d / "a.json").write_text('{"uid": "x"}\n', encoding="utf-8")
    assert check() is False  # no status, no verified flag
    (d / "a.json").write_text('{"uid": "x", "verified": true}\n', encoding="utf-8")
    assert check() is True
    (d / "a.json").write_text('{"uid": "x", "verified": false}\n', encoding="utf-8")
    assert check() is False


def test_checkpoint_roundtrip_restores_context(tmp_path, repo):
    ctx, d = _ctx(tmp_path, repo)
    ctx.completed.add("residency_enforcement")
    ctx.blocked["exporter_replacement"] = "approval_required"
    ctx.retries["cpu_suite"] = 2
    run = rg.build_recovery_goal(ctx, criteria=(("x", lambda: True),))
    rg.dump_checkpoint(run, ctx, d / "ck.json")
    restored = rg.load_checkpoint(d / "ck.json")
    assert restored is not None
    assert restored.run_dir == ctx.run_dir and restored.repo_root == ctx.repo_root
    assert restored.completed == {"residency_enforcement"}
    assert restored.blocked == {"exporter_replacement": "approval_required"}
    assert restored.retries == {"cpu_suite": 2}
    assert rg.load_checkpoint(d / "missing.json") is None


def test_permission_marker_stops_for_approval(tmp_path, repo):
    from optimizer_platform.modules.operations.approval_ledger import ApprovalLedger
    ctx, _d = _ctx(tmp_path, repo)
    run = rg.build_recovery_goal(ctx, criteria=(("needs-approval", lambda: False),))
    led = ApprovalLedger(tmp_path / "ledger.json")  # no approval entry
    decision = rg.drive_with_transport(run, lambda _p: "NEED_PERMISSION: exporter replacement",
                                       ctx.fingerprint, ledger=led, operation="impl",
                                       scope="repo", target_sha="sha1")
    assert decision is Decision.ASK_PERMISSION