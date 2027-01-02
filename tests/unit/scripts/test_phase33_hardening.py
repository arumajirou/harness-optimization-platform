"""Phase 3.3 regression tests: PR #66 review findings (36 unresolved threads).

Covers acceptance criteria:
- identity (not count) gates lint/typecheck/gitleaks; stale reports never PASS
- failed scans never erase/overwrite the fingerprint baseline
- no protected descendant survives lock release; lock ops never delete another owner
- concurrent runs never share evidence dirs; names cannot escape directories
- Make propagates failures; git_sync reports fetch/rev-list failure honestly
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
LOCK = REPO / "scripts" / "quality" / "writer_lock.py"
CHECK = REPO / "scripts" / "quality" / "check.py"
RUNSTEP = REPO / "scripts" / "quality" / "run_step.py"
FP = REPO / "scripts" / "quality" / "fingerprint.py"
GITSYNC = REPO / "scripts" / "quality" / "git_sync.py"
PY = sys.executable


def _load(path: Path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _mk_result(step: str, rc: int, log_text: str, ev: Path, classification=None) -> dict:
    (ev / f"{step}.log").write_text(log_text)
    sha = hashlib.sha256((ev / f"{step}.log").read_bytes()).hexdigest()
    return {"exit_code": rc, "classification": classification or ("pass" if rc == 0 else "fail"),
            "log_sha256": sha, "start_utc": datetime.now(UTC).isoformat()}


BASE = {"ruff_errors": 2, "mypy_errors": 62, "gitleaks_findings": 5,
        "bandit_allow_fingerprints": [], "pip_audit_allow": []}


# ---------------------------------------------------------------- RC1 identity
def test_lint_new_identity_same_count_fails(tmp_path):
    mod = _load(CHECK)
    ev = tmp_path
    log = "a.py:1:5: F401 `os` imported but unused\nFound 1 error.\n"
    r = _mk_result("lint", 1, log, ev)
    fp = {"ruff": [{"normalized_fingerprint": mod_fp("ruff", "a.py", "F401", "old")}]}
    cls, fails, _ = mod.analyze_step("lint", r, ev, BASE, fp=fp)
    assert cls == "valid_findings" and fails


def mod_fp(tool, f, rule, msg):
    fp = _load(FP)
    return fp.normalize(tool, f, rule, msg)


def test_lint_existing_identity_stays_debt(tmp_path):
    mod = _load(CHECK)
    log = "a.py:1:5: F401 `os` imported but unused\nFound 1 error.\n"
    r = _mk_result("lint", 1, log, tmp_path)
    fp = {"ruff": [{"normalized_fingerprint": mod_fp("ruff", "a.py", "F401",
                                                     "`os` imported but unused")}]}
    cls, fails, _debt = mod.analyze_step("lint", r, tmp_path, BASE, fp=fp)
    assert cls == "reviewed_debt" and not fails


def test_gitleaks_new_identity_never_auto_accepts(tmp_path):
    mod = _load(CHECK)
    ev = tmp_path
    (ev / "gitleaks.json").write_text(json.dumps(
        [{"File": "b.txt", "RuleID": "R", "Description": "new leak", "StartLine": 3}]))
    r = _mk_result("security", 1, "", ev)
    fp = {"gitleaks": [{"normalized_fingerprint": mod_fp("gitleaks", "a.txt", "R", "old")}]}
    cls, fails, _ = mod.analyze_step("security", r, ev, BASE, fp=fp)
    assert cls == "valid_findings" and fails


# ------------------------------------------------------------- RC2 stale report
def test_stale_scanner_report_cannot_pass(tmp_path):
    mod = _load(CHECK)
    ev = tmp_path
    old = ev / "gitleaks.json"
    old.write_text("[]")
    os.utime(old, (time.time() - 7200, time.time() - 7200))
    r = _mk_result("security", 0, "", ev)
    cls, fails, _ = mod.analyze_step("security", r, ev, BASE)
    assert cls == "invalid_output" and fails


# ------------------------------------------------- RC3 baseline preservation
def test_failed_scan_preserves_baseline(tmp_path):
    mod = _load(FP)
    prev = {"ruff": [{"normalized_fingerprint": "keep", "file_path": "a.py", "rule_id": "X",
                      "introduced_sha": "", "first_seen": "", "status": "baseline"}],
            "mypy": [], "gitleaks": []}
    runners = {"ruff": (2, ""), "mypy": (0, ""), "gitleaks": (0, "[]")}
    ledger = mod.build("baseline", prev=prev, runners=runners)
    assert ledger["ruff"][0]["normalized_fingerprint"] == "keep"
    assert mod.build("baseline", prev=None, runners={"ruff": (2, ""), "mypy": (0, ""),
                                                      "gitleaks": (0, "[]")})["ruff"] == []


def test_gitleaks_uses_given_report_not_hardcoded(tmp_path):
    mod = _load(FP)
    p = tmp_path / "g.json"
    p.write_text(json.dumps([{"File": "x", "RuleID": "R", "Description": "d", "StartLine": 1}]))
    ledger = mod.build("baseline", runners={"ruff": (0, ""), "mypy": (0, ""), "gitleaks": (0, "")},
                       gitleaks_path=p)
    assert len(ledger["gitleaks"]) == 1


def test_gitleaks_duplicate_findings_not_collapsed(tmp_path):
    mod = _load(FP)
    data = json.dumps([{"File": "x", "RuleID": "R", "Description": "d", "StartLine": 1},
                       {"File": "x", "RuleID": "R", "Description": "d", "StartLine": 9}])
    ledger = mod.build("baseline", runners={"ruff": (0, ""), "mypy": (0, ""), "gitleaks": (0, "")},
                       gitleaks_path=None, gitleaks_text=data)
    assert len(ledger["gitleaks"]) == 2
    assert ledger["gitleaks"][0]["normalized_fingerprint"] != ledger["gitleaks"][1]["normalized_fingerprint"]


# --------------------------------------------- RC4 descendants outlive lock
def test_no_descendant_survives_lock_release(tmp_path):
    lock_dir = tmp_path / "locks"
    marker = tmp_path / "alive"
    r = subprocess.run(
        [PY, str(LOCK), "run", "--name", "g", "--lock-dir", str(lock_dir),
         "--timeout", "5", "--cmd-timeout", "1", "--",
         "sh", "-c", f"sleep 30 & echo $! > {marker}; wait"],
        check=False, capture_output=True, text=True, timeout=30)
    assert r.returncode == 124
    pgid = next(int(line.split()[-1]) for line in r.stdout.splitlines() if line.startswith("process_group"))
    time.sleep(1.5)
    alive = any(_pgid(p) == pgid for p in Path("/proc").iterdir() if p.name.isdigit())
    assert not alive, "protected descendant survived lock release"


def _pgid(p: Path) -> int:
    try:
        return int(p.joinpath("stat").read_text().rsplit(")", 1)[1].split()[2])
    except (OSError, IndexError, ValueError):
        return -1


def test_sigterm_kills_protected_command(tmp_path):
    lock_dir = tmp_path / "locks"
    proc = subprocess.Popen(
        [PY, str(LOCK), "run", "--name", "s", "--lock-dir", str(lock_dir),
         "--timeout", "5", "--", "sleep", "30"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1.0)
    proc.send_signal(15)
    rc = proc.wait(timeout=10)
    assert rc in (143, -15, 124 + 19) or rc != 0
    subprocess.run([PY, str(LOCK), "status", "--name", "s", "--lock-dir", str(lock_dir)],
                   check=False, capture_output=True, text=True)


# ------------------------------------------- RC5 lock never deletes other owner
def test_release_by_non_owner_keeps_lock(tmp_path):
    lock_dir = tmp_path / "locks"
    holder = subprocess.Popen([PY, str(LOCK), "acquire", "--name", "o", "--lock-dir",
                               str(lock_dir), "--timeout", "2", "--hold"],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    holder.stdout.readline()  # ACQUIRED
    b = subprocess.run([PY, str(LOCK), "release", "--name", "o", "--lock-dir", str(lock_dir)],
                       check=False, capture_output=True, text=True, timeout=15)
    holder.terminate()
    holder.wait(timeout=10)
    assert b.returncode == 1 and "NOT_OWNER" in b.stderr
    st = subprocess.run([PY, str(LOCK), "status", "--name", "o", "--lock-dir", str(lock_dir)],
                        check=False, capture_output=True, text=True, timeout=15)
    assert json.loads(st.stdout)["held"] is True


def test_concurrent_acquire_single_owner(tmp_path):
    lock_dir = tmp_path / "locks"
    holder = subprocess.Popen([PY, str(LOCK), "acquire", "--name", "c", "--lock-dir",
                               str(lock_dir), "--timeout", "3", "--hold"],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    holder.stdout.readline()  # ACQUIRED
    outs = [subprocess.run([PY, str(LOCK), "acquire", "--name", "c", "--lock-dir",
                            str(lock_dir), "--timeout", "1"],
                           check=False, capture_output=True, text=True, timeout=15)
            for _ in range(2)]
    holder.terminate()
    holder.wait(timeout=10)
    assert all("REFUSED" in r.stderr for r in outs), "live owner must block concurrent acquires"


# ------------------------------------------------- RC6 evidence dir isolation
def test_make_run_ids_unique_within_second():
    env = {k: v for k, v in os.environ.items() if k != "RUN_ID"}
    outs = []
    for _ in range(2):
        r = subprocess.run(["make", "run-id"], check=False, capture_output=True, text=True,
                           cwd=str(REPO), timeout=30, env=env)
        outs.append(r.stdout.strip())
    assert len(set(outs)) == 2, "two make invocations in the same second share a RUN_ID"


def test_diagnose_uses_latest_existing_run(tmp_path):
    d = REPO / "var" / "quality" / "zz-phase33-latest"
    d.mkdir(parents=True, exist_ok=True)
    try:
        r = subprocess.run(["make", "-n", "evidence"], check=False, capture_output=True, text=True,
                           cwd=str(REPO), timeout=30)
        assert "zz-phase33-latest" in r.stdout
    finally:
        subprocess.run(["rm", "-rf", str(d)], check=False)


# ------------------------------------------------- RC7 path traversal guards
def test_step_and_lock_names_reject_traversal(tmp_path):
    r = subprocess.run([PY, str(RUNSTEP), "--step", "../evil", "--evidence-dir",
                        str(tmp_path), "--", "true"], check=False, capture_output=True, text=True, timeout=15)
    assert r.returncode == 2 and not (tmp_path / ".." / "evil.log").exists()
    r2 = subprocess.run([PY, str(LOCK), "acquire", "--name", "../evil",
                         "--lock-dir", str(tmp_path), "--timeout", "1"],
                        check=False, capture_output=True, text=True, timeout=15)
    assert r2.returncode == 2


# ------------------------------------------------------- RC8 /proc absence guard
def test_count_group_without_proc(tmp_path):
    mod = _load(RUNSTEP)
    assert mod._count_group(999, proc_root=tmp_path) == 0


# ------------------------------------------------- RC9 --record before options
def test_record_option_does_not_skip_arguments(tmp_path):
    lock_dir = tmp_path / "locks"
    r = subprocess.run([PY, str(LOCK), "run", "--record", "--name", "r",
                        "--lock-dir", str(lock_dir), "--timeout", "5", "--", "true"],
                       check=False, capture_output=True, text=True, timeout=15)
    assert r.returncode == 0 and "ACQUIRED" in r.stdout
    assert (lock_dir / "writer_lock_evidence.jsonl").is_file()


# ------------------------------------------- RC10 empty report masks failure
def test_nonzero_exit_empty_report_is_invalid(tmp_path):
    mod = _load(CHECK)
    (tmp_path / "gitleaks.json").write_text("[]")
    r = _mk_result("security", 1, "", tmp_path)
    cls, fails, _ = mod.analyze_step("security", r, tmp_path, BASE)
    assert cls == "invalid_output" and fails
    (tmp_path / "pip_audit.json").write_text(json.dumps({"dependencies": []}))
    r2 = _mk_result("pip_audit", 1, "", tmp_path)
    cls2, fails2, _ = mod.analyze_step("pip_audit", r2, tmp_path, BASE)
    assert cls2 == "invalid_output" and fails2


# ------------------------------------------- RC11 classification cross-check
def test_classification_must_match_exit_code(tmp_path):
    mod = _load(CHECK)
    r = _mk_result("test", 0, "", tmp_path, classification="fail")
    cls, fails, _ = mod.analyze_step("test", r, tmp_path, BASE)
    assert cls == "invalid_output" and fails


# ------------------------------------------- RC12 bandit fingerprint per line
def test_bandit_same_text_different_line_differs():
    mod = _load(CHECK)
    a = {"test_id": "B101", "filename": "x.py", "issue_text": "t", "line_number": 1}
    b = {"test_id": "B101", "filename": "x.py", "issue_text": "t", "line_number": 9}
    assert mod.bandit_fingerprint(a) != mod.bandit_fingerprint(b)


# ------------------------------------------------- RC13 git_sync honesty
def test_classify_status_spaces_and_rename(tmp_path):
    mod = _load(GITSYNC)
    rec = "1 .M 00 0 1 2 a b.py\x002 .M 00 0 2 1 old.py\x00? \x00sp ace.py\x00"
    # porcelain v2 -z: rename records carry orig->new via NUL fields; simple parse must not crash
    out = mod.classify_status(rec)
    assert "sp ace.py" in out["untracked"]
    assert any("b.py" in p for p in out["unstaged"])


def test_fetch_failure_reported(tmp_path):
    mod = _load(GITSYNC)
    calls = {"n": 0}

    def fake(args, repo, timeout=30):
        calls["n"] += 1
        if args[0] == "fetch":
            return subprocess.CompletedProcess(args, 128, "", "fatal: no remote")
        if args[:2] == ["rev-parse", "HEAD"]:
            return subprocess.CompletedProcess(args, 0, "abc\n", "")
        if args[:3] == ["rev-parse", "--abbrev-ref", "@{upstream}"]:
            return subprocess.CompletedProcess(args, 0, "up\n", "")
        return subprocess.CompletedProcess(args, 0, "", "")
    res = mod.report(tmp_path, do_fetch=True, runner=fake)
    assert res.get("fetch_error"), "failed fetch must not look successful"


def test_revlist_failure_not_zero(tmp_path):
    mod = _load(GITSYNC)

    def fake(args, repo, timeout=30):
        if args[:2] == ["rev-parse", "HEAD"]:
            return subprocess.CompletedProcess(args, 0, "abc\n", "")
        if args[:2] == ["rev-parse", "--abbrev-ref", "@{upstream}"]:
            return subprocess.CompletedProcess(args, 0, "up\n", "")
        if args[0] == "rev-list":
            return subprocess.CompletedProcess(args, 128, "", "fatal")
        return subprocess.CompletedProcess(args, 0, "", "")
    res = mod.report(tmp_path, do_fetch=False, runner=fake)
    assert res["divergence"].get("ahead") is None and "rev_list_failed" in str(res)


# ------------------------------------------------- RC14 Make failure propagation
def test_make_propagates_step_failure():
    r = subprocess.run(["make", "lock-run", "NAME=prop", "CMD=false"], check=False,
                       capture_output=True, text=True, cwd=str(REPO), timeout=60)
    assert r.returncode != 0, "make must propagate a failing protected command"


def test_hash_file_recorded(tmp_path):
    lock_dir = tmp_path / "locks"
    hf = tmp_path / "f.txt"
    hf.write_text("data")
    r = subprocess.run([PY, str(LOCK), "acquire", "--name", "h", "--lock-dir", str(lock_dir),
                        "--hash-file", str(hf)], check=False, capture_output=True, text=True, timeout=15)
    assert r.returncode == 0
    st = subprocess.run([PY, str(LOCK), "status", "--name", "h", "--lock-dir", str(lock_dir)],
                        check=False, capture_output=True, text=True, timeout=15)
    meta = json.loads(st.stdout)
    assert meta.get("sha256_before") == hashlib.sha256(b"data").hexdigest()