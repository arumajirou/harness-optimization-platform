"""UDEO v3.0 campaign runner unit tests (TDD, stdlib-only runner)."""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
RUNNER = REPO / "scripts" / "udeo_campaign.py"
sys.path.insert(0, str(REPO / "scripts"))

import udeo_campaign as uc  # noqa: E402


def _manifest(tmp_path: Path) -> dict:
    return {
        "campaign_id": "test-campaign",
        "fixed_sha": "0" * 40,
        "tasks": [
            {
                "id": "T1",
                "batch": "B01",
                "deps": [],
                "command": [sys.executable, "-c", "print('ok')"],
                "resources": {"cpu": 1, "gpu": 0, "writer": False, "bench": False},
                "timeout": 30,
                "retry": 1,
                "acceptance": {"type": "exit_code", "value": 0},
            },
            {
                "id": "T2",
                "batch": "B01",
                "deps": ["T1"],
                "command": [sys.executable, "-c", "print('ok')"],
                "resources": {"cpu": 1, "gpu": 0, "writer": False, "bench": False},
                "timeout": 30,
                "retry": 1,
                "acceptance": {"type": "summary", "pattern": "ok"},
            },
        ],
    }


def test_manifest_validation_rejects_bad_deps(tmp_path):
    m = _manifest(tmp_path)
    m["tasks"][1]["deps"] = ["MISSING"]
    with pytest.raises(uc.ManifestError):
        uc.validate_manifest(m)
    m2 = _manifest(tmp_path)
    m2["tasks"].append(dict(m2["tasks"][0], id="T1"))
    with pytest.raises(uc.ManifestError):
        uc.validate_manifest(m2)


def test_task_key_stable_and_arg_sensitive(tmp_path):
    m = _manifest(tmp_path)
    k1 = uc.task_key(m["tasks"][0], tree="a" * 40, dep_hash="d", tool_versions={"py": "3.13"})
    k2 = uc.task_key(m["tasks"][0], tree="a" * 40, dep_hash="d", tool_versions={"py": "3.13"})
    k3 = uc.task_key(m["tasks"][0], tree="b" * 40, dep_hash="d", tool_versions={"py": "3.13"})
    assert k1 == k2
    assert k1 != k3


def test_run_writes_results_and_progress(tmp_path):
    m = _manifest(tmp_path)
    state = tmp_path / "state"
    rc = uc.run_campaign(m, state_dir=state, dry_run=False, only=None, runner_lock_holder=None)
    assert rc == 0
    results = [json.loads(l) for l in (state / "task_results.jsonl").read_text().splitlines()]
    assert [r["task_id"] for r in results] == ["T1", "T2"]
    assert all(r["status"] == "VERIFIED" for r in results)
    prog = json.loads((state / "progress.json").read_text())
    assert prog["completed"] == 2 and prog["total"] == 2


def test_transient_retry_then_failure(tmp_path):
    m = _manifest(tmp_path)
    m["tasks"][0]["command"] = [sys.executable, "-c", "import sys; sys.exit(124)"]
    m["tasks"][0]["retry"] = 3
    m["tasks"] = m["tasks"][:1]
    state = tmp_path / "state"
    rc = uc.run_campaign(m, state_dir=state, dry_run=False, only=None, runner_lock_holder=None,
                         retry_sleep=0.0)
    assert rc == 1
    r = json.loads((state / "task_results.jsonl").read_text().splitlines()[0])
    assert r["status"] == "FAILED_WITH_EVIDENCE"
    assert r["attempts"] == 3


def test_defect_no_retry(tmp_path):
    m = _manifest(tmp_path)
    m["tasks"][0]["command"] = [sys.executable, "-c", "import sys; sys.exit(1)"]
    m["tasks"][0]["retry"] = 3
    m["tasks"] = m["tasks"][:1]
    state = tmp_path / "state"
    uc.run_campaign(m, state_dir=state, dry_run=False, only=None, runner_lock_holder=None,
                    retry_sleep=0.0)
    r = json.loads((state / "task_results.jsonl").read_text().splitlines()[0])
    assert r["attempts"] == 1
    assert r["status"] == "FAILED_WITH_EVIDENCE"


def test_dry_run_executes_nothing(tmp_path):
    m = _manifest(tmp_path)
    m["tasks"][0]["command"] = [sys.executable, "-c", "open('%s/should_not_exist','w')" % tmp_path]
    state = tmp_path / "state"
    rc = uc.run_campaign(m, state_dir=state, dry_run=True, only=None, runner_lock_holder=None)
    assert rc == 0
    assert not (tmp_path / "should_not_exist").exists()


def test_verify_requires_summary_line(tmp_path):
    """v1 evidence-integrity gap regression: missing summary => not VERIFIED."""
    state = tmp_path / "state"
    ev = state / "evidence" / "k1"
    ev.mkdir(parents=True)
    (ev / "result.json").write_text(json.dumps({"task_id": "T1", "exit_code": 0,
                                                "acceptance": {"type": "summary", "pattern": "passed"}}))
    (ev / "stdout.log").write_text("no summary line here\n")
    ok = uc.verify_evidence(ev)
    assert ok is False


def test_resume_skips_verified(tmp_path):
    m = _manifest(tmp_path)
    counter = tmp_path / "counter"
    m["tasks"][0]["command"] = [sys.executable, "-c",
                                "open(r'%s','a').write('x')" % counter]
    state = tmp_path / "state"
    uc.run_campaign(m, state_dir=state, dry_run=False, only=None, runner_lock_holder=None)
    assert counter.read_text() == "x"
    # identical manifest => cache hit => command must NOT re-execute
    rc = uc.run_campaign(m, state_dir=state, dry_run=False, only=None, runner_lock_holder=None)
    assert rc == 0
    assert counter.read_text() == "x", "cached task must not re-execute"


def _overlap_task(tid: str, log: Path, extra: str = "") -> dict:
    return {
        "id": tid, "batch": "B01", "deps": [], "timeout": 30, "retry": 1,
        "command": f"echo '{tid} start' | tee -a {log} > /dev/null; sleep 0.3; echo '{tid} end' >> {log}",
        "resources": {"cpu": 1},
        "acceptance": {"type": "exit_code", "value": 0},
    }


def _max_depth(log: Path) -> int:
    depth = 0
    peak = 0
    for line in log.read_text().splitlines():
        depth += 1 if line.endswith("start") else -1
        peak = max(peak, depth)
    return peak


def test_concurrent_independent_and_cpu_cap(tmp_path):
    """§4: independent tasks overlap, but CPU slots cap concurrency."""
    log = tmp_path / "ov.log"
    m = _manifest(tmp_path)
    m["resource_policy"] = {"cpu_max": 2}
    m["tasks"] = [_overlap_task(f"X{i}", log) for i in range(4)]
    state = tmp_path / "state"
    t0 = time.monotonic()
    rc = uc.run_campaign(m, state_dir=state, dry_run=False, only=None,
                         runner_lock_holder=None, retry_sleep=0.0)
    assert rc == 0
    assert _max_depth(log) <= 2, "cpu_max=2 must cap concurrent starts"
    assert time.monotonic() - t0 < 4 * 0.3, "4 tasks at cap 2 must overlap"


def test_dependency_order_and_bench_isolation(tmp_path):
    """§4: dependent order guaranteed; bench tasks serialize."""
    log = tmp_path / "ord.log"
    m = _manifest(tmp_path)
    a = _overlap_task("A", log)
    b = dict(_overlap_task("B", log), deps=["A"],
             command=f"echo 'B start' | tee -a {log} > /dev/null; sleep 0.1; echo 'B end' >> {log}")
    c = dict(_overlap_task("C", log), resources={"cpu": 1, "bench": True})
    d = dict(_overlap_task("D", log), resources={"cpu": 1, "bench": True})
    m["tasks"] = [a, b, c, d]
    state = tmp_path / "state"
    rc = uc.run_campaign(m, state_dir=state, dry_run=False, only=None,
                         runner_lock_holder=None, retry_sleep=0.0)
    assert rc == 0
    lines = log.read_text().splitlines()
    assert lines.index("A end") < lines.index("B start"), "dep order violated"
    # bench tasks C/D serialize: no interleaved start/end among C/D lines
    cd_lines = [l for l in lines if l.startswith(("C", "D"))]
    depth = peak = 0
    for l in cd_lines:
        depth += 1 if l.endswith("start") else -1
        peak = max(peak, depth)
    assert peak <= 1


def _max_depth_from(lines, idxs) -> int:
    depth = peak = 0
    for l in lines:
        depth += 1 if l.endswith("start") else -1
        peak = max(peak, depth)
    return peak


def test_writer_gpu_exclusion(tmp_path):
    log = tmp_path / "wg.log"
    m = _manifest(tmp_path)
    m["tasks"] = [
        dict(_overlap_task("W1", log), resources={"cpu": 1, "writer": True}),
        dict(_overlap_task("W2", log), resources={"cpu": 1, "writer": True}),
        dict(_overlap_task("G1", log), resources={"cpu": 1, "gpu": True}),
        dict(_overlap_task("G2", log), resources={"cpu": 1, "gpu": True}),
    ]
    state = tmp_path / "state"
    rc = uc.run_campaign(m, state_dir=state, dry_run=False, only=None,
                         runner_lock_holder=None, retry_sleep=0.0)
    assert rc == 0
    lines = log.read_text().splitlines()
    ws = [i for i, l in enumerate(lines) if l.startswith("W")]
    gs = [i for i, l in enumerate(lines) if l.startswith("G")]
    assert _max_depth_from([lines[i] for i in ws], ws) <= 1
    assert _max_depth_from([lines[i] for i in gs], gs) <= 1


def test_cycle_rejected():
    m = _manifest(Path("."))
    m["tasks"][1]["deps"] = []
    m["tasks"].append(dict(m["tasks"][0], id="T3", deps=["T2"]))
    m["tasks"][1]["deps"] = ["T3"]
    with pytest.raises(uc.ManifestError):
        uc.validate_manifest(m)


def test_dep_failure_cascades_independent_continues(tmp_path):
    m = _manifest(tmp_path)
    m["tasks"] = [
        dict(_overlap_task("BAD", tmp_path / "b.log"),
             command="exit 1", retry=1),
        dict(_overlap_task("AFTER", tmp_path / "b.log"), deps=["BAD"]),
        dict(_overlap_task("INDEP", tmp_path / "b.log")),
    ]
    state = tmp_path / "state"
    rc = uc.run_campaign(m, state_dir=state, dry_run=False, only=None,
                         runner_lock_holder=None, retry_sleep=0.0)
    assert rc == 1
    done = json.loads((state / "progress.json").read_text())["done"]
    assert done["BAD"] == "FAILED_WITH_EVIDENCE"
    assert done["AFTER"] == "BLOCKED"
    assert done["INDEP"] == "VERIFIED", "independent task must continue"


def test_timeout_kills_process_group(tmp_path):
    m = _manifest(tmp_path)
    m["tasks"] = [dict(_overlap_task("SLOW", tmp_path / "s.log"),
                       command="sleep 30", timeout=1, retry=1)]
    state = tmp_path / "state"
    t0 = time.monotonic()
    rc = uc.run_campaign(m, state_dir=state, dry_run=False, only=None,
                         runner_lock_holder=None, retry_sleep=0.0)
    assert rc == 1
    assert time.monotonic() - t0 < 10, "timeout must bound the task"
    r = json.loads((state / "task_results.jsonl").read_text().splitlines()[0])
    assert r["exit_code"] == 124


def test_duplicate_launch_rejected(tmp_path):
    import fcntl
    state = tmp_path / "state"
    state.mkdir()
    fd = (state / "runner.lock").open("w")
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    m = _manifest(tmp_path)
    rc = uc.run_campaign(m, state_dir=state, dry_run=False, only=None,
                         runner_lock_holder=None)
    assert rc == 2, "second runner must refuse while lock held"
    fd.close()


def test_internal_thread_env_capped(tmp_path, monkeypatch):
    monkeypatch.delenv("OMP_NUM_THREADS", raising=False)
    m = _manifest(tmp_path)
    t = dict(_overlap_task("ENV", tmp_path / "e.log"),
             command="echo $OMP_NUM_THREADS",
             resources={"cpu": 3},
             acceptance={"type": "summary", "pattern": r"^3$"})
    m["tasks"] = [t]
    state = tmp_path / "state"
    rc = uc.run_campaign(m, state_dir=state, dry_run=False, only=None,
                         runner_lock_holder=None, retry_sleep=0.0)
    assert rc == 0


def test_cache_invalidation_on_input_change(tmp_path):
    counter = tmp_path / "c"
    m = _manifest(tmp_path)
    t = dict(_overlap_task("K", counter.parent / "k.log"),
             command=f"echo x >> {counter}", retry=1)
    m["tasks"] = [t]
    state = tmp_path / "state"
    uc.run_campaign(m, state_dir=state, dry_run=False, only=None, runner_lock_holder=None)
    assert counter.read_text() == "x\n"
    uc.run_campaign(m, state_dir=state, dry_run=False, only=None, runner_lock_holder=None)
    assert counter.read_text() == "x\n", "unchanged input must reuse"
    t["command"] = f"echo y >> {counter}"  # input change => invalidation
    uc.run_campaign(m, state_dir=state, dry_run=False, only=None, runner_lock_holder=None)
    assert counter.read_text() == "x\ny\n", "changed input must re-execute"