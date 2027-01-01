"""Phase 3.2 regression tests for PR #66 review findings (P3.2-01..06 + security).

Each test mirrors one review finding. Negative controls use temporary fixtures.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import signal
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
LOCK = REPO / "scripts" / "quality" / "writer_lock.py"
RUNNER = REPO / "scripts" / "quality" / "run_step.py"
CHECK = REPO / "scripts" / "quality" / "check.py"


def _load(path: Path):
    spec = importlib.util.spec_from_file_location(f"p32_{path.stem}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------- P3.2-02
def test_scanner_probe_mocked_without_gitleaks(monkeypatch):
    mod = _load(CHECK)
    monkeypatch.setattr(mod.shutil, "which", lambda _x: None)
    monkeypatch.setattr(mod.importlib.util, "find_spec", lambda _n: None)
    avail = mod.security_tools_available()
    assert avail == {"gitleaks": False, "bandit": False, "pip_audit": False}
    missing = mod.missing_security_tools(avail)
    assert missing == ["bandit", "gitleaks", "pip_audit"]
    assert mod.decide_verdict([], missing) == "BLOCKED"


# ---------------------------------------------------------------- P3.2-03
def _run_lock(tmp_path, extra, cmd, timeout=30, name="pyproject"):
    return subprocess.run(
        [sys.executable, str(LOCK), "run", "--name", name,
         "--lock-dir", str(tmp_path), "--timeout", str(timeout), *extra,
         "--", *cmd],
        check=False, capture_output=True, text=True, timeout=timeout + 10)


def test_lock_run_holds_and_releases(tmp_path):
    p = subprocess.Popen(
        [sys.executable, str(LOCK), "run", "--name", "x",
         "--lock-dir", str(tmp_path), "--", "sh", "-c", "sleep 1.5"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(0.5)
    st = subprocess.run([sys.executable, str(LOCK), "status", "--name", "x",
                         "--lock-dir", str(tmp_path)],
                         check=False, capture_output=True, text=True)
    meta = json.loads(st.stdout)
    assert meta["held"] and meta["pid_alive"]
    p.wait(timeout=10)
    assert p.returncode == 0
    st2 = subprocess.run([sys.executable, str(LOCK), "status", "--name", "x",
                          "--lock-dir", str(tmp_path)],
                          check=False, capture_output=True, text=True)
    assert not json.loads(st2.stdout)["held"]


def test_lock_run_second_writer_refused(tmp_path):
    p = subprocess.Popen(
        [sys.executable, str(LOCK), "run", "--name", "x",
         "--lock-dir", str(tmp_path), "--", "sh", "-c", "sleep 1.5"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(0.4)
    r = _run_lock(tmp_path, ["--timeout", "0.5"], ["true"], timeout=5, name="x")
    assert r.returncode == 1
    p.wait(timeout=10)


def test_lock_run_releases_on_sigterm(tmp_path):
    p = subprocess.Popen(
        [sys.executable, str(LOCK), "run", "--name", "x",
         "--lock-dir", str(tmp_path), "--", "sh", "-c", "sleep 5"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(0.5)
    p.send_signal(signal.SIGTERM)
    rc = p.wait(timeout=10)
    assert rc == 143
    st = subprocess.run([sys.executable, str(LOCK), "status", "--name", "x",
                         "--lock-dir", str(tmp_path)],
                         check=False, capture_output=True, text=True)
    assert not json.loads(st.stdout)["held"]


def test_lock_run_cmd_timeout(tmp_path):
    r = _run_lock(tmp_path, ["--cmd-timeout", "0.5"], ["sh", "-c", "sleep 5"], timeout=10)
    assert r.returncode == 124
    st = subprocess.run([sys.executable, str(LOCK), "status", "--name", "pyproject",
                         "--lock-dir", str(tmp_path)],
                         check=False, capture_output=True, text=True)
    assert not json.loads(st.stdout)["held"]


# ---------------------------------------------------------------- P3.2-04
def test_dev_extras_declare_ruff_and_mypy():
    import tomllib
    data = tomllib.loads((REPO / "pyproject.toml").read_text())
    dev = data["project"]["optional-dependencies"]["dev"]
    assert any(s.split()[0].split("==")[0] == "ruff" for s in dev)
    assert any(s.split()[0].split("==")[0] == "mypy" for s in dev)


# ---------------------------------------------------------------- P3.2-05 / security
BASE = {"ruff_errors": 2, "mypy_errors": 62, "gitleaks_findings": 5,
        "bandit_allow_fingerprints": [], "pip_audit_allow": []}


def _entry(**over):
    from datetime import date, timedelta
    today = date.today()
    e = {"id": "GHSA-old", "package": "mcp", "version": "1.29.0",
         "path": "semgrep 1.190.0 -> mcp", "reviewed_at": today.isoformat(),
         "reassess_by": (today + timedelta(days=90)).isoformat()}
    e.update(over)
    return e


def _pa(tmp_path, entries, dep=("mcp", "1.29.0", "GHSA-old")):
    ev = tmp_path
    ev.mkdir(exist_ok=True)
    (ev / "pip_audit.log").write_text("x\n")
    result = {"step": "pip_audit", "exit_code": 1, "classification": "fail",
              "log_sha256": hashlib.sha256(b"x\n").hexdigest()}
    (ev / "pip_audit.result.json").write_text(json.dumps(result))
    (ev / "pip_audit.json").write_text(json.dumps(
        {"dependencies": [{"name": dep[0], "version": dep[1],
                           "vulns": [{"id": dep[2]}]}]}))
    return _load(CHECK).analyze_step("pip_audit", result, ev,
                                     dict(BASE, pip_audit_allow=entries))


def test_expired_exception_fails(tmp_path):
    _cls, fails, _ = _pa(tmp_path, [_entry(reassess_by="2020-01-01")])
    assert fails and any("expir" in f or "reassess" in f for f in fails)


def test_bad_iso_date_fails(tmp_path):
    _cls, fails, _ = _pa(tmp_path, [_entry(reviewed_at="not-a-date")])
    assert fails and any("date" in f or "metadata" in f for f in fails)


def test_review_order_fails(tmp_path):
    _cls, fails, _ = _pa(tmp_path, [_entry(reviewed_at="2027-05-01",
                                          reassess_by="2027-04-01")])
    assert fails


def test_same_ghsa_different_package_fails(tmp_path):
    _cls, fails, _ = _pa(tmp_path, [_entry()], dep=("urllib3", "2.0.0", "GHSA-old"))
    assert fails and any("package" in f for f in fails)


def test_path_must_match_package(tmp_path):
    _cls, fails, _ = _pa(tmp_path, [_entry(path="semgrep -> semgrep")])
    assert fails


def test_valid_exception_is_reviewed_debt(tmp_path):
    _cls, fails, _ = _pa(tmp_path, [_entry()])
    assert _cls == "reviewed_debt" and not fails


# ---------------------------------------------------------------- P3.2-06
def test_run_step_timeout_kills_process_group(tmp_path):
    r = subprocess.run(
        [sys.executable, str(RUNNER), "--step", "pg", "--evidence-dir", str(tmp_path),
         "--timeout", "1", "--", "sh", "-c", "sleep 30 & sleep 30"],
        check=False, capture_output=True, text=True, timeout=30)
    assert r.returncode == 124
    result = json.loads((tmp_path / "pg.result.json").read_text())
    assert result["classification"] == "timeout"
    assert result["descendants_remaining"] == 0
    pgid = result["process_group"]
    survivors = []
    for p in Path("/proc").iterdir():
        if p.name.isdigit():
            try:
                fields = p.joinpath("stat").read_text().rsplit(")", 1)[1].split()
                if int(fields[2]) == pgid:
                    survivors.append(p.name)
            except (OSError, IndexError, ValueError):
                continue
    assert survivors == []


def test_run_step_normal_pass(tmp_path):
    r = subprocess.run(
        [sys.executable, str(RUNNER), "--step", "ok", "--evidence-dir", str(tmp_path),
         "--timeout", "10", "--", "sh", "-c", "echo hi"],
        check=False, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0
    result = json.loads((tmp_path / "ok.result.json").read_text())
    assert result["classification"] == "pass"
    assert result["log_sha256"] == hashlib.sha256(
        (tmp_path / "ok.log").read_bytes()).hexdigest()