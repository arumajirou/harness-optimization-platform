"""V2 acceptance tests: baseline fingerprints, writer lock, CI command parity,
security tooling survey, existing-file protection. TDD: written before implementation.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
Q = REPO / "scripts" / "quality"
FP = Q / "fingerprint.py"
LOCK = Q / "writer_lock.py"


def run(cmd, cwd=REPO, timeout=60, **kw):
    return subprocess.run(cmd, cwd=str(cwd), capture_output=True, check=False,
                          text=True, timeout=timeout, **kw)


# --- Task 1: fingerprint ledger ---
def test_fingerprint_module_exists():
    assert FP.is_file()


def test_fingerprint_normalization_stable():
    sys.path.insert(0, str(Q))
    import importlib.util
    spec = importlib.util.spec_from_file_location("fingerprint", FP)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    # line numbers must NOT affect the fingerprint (they shift); rule+file+message must
    a = mod.normalize("ruff", "src/x.py", "TRY004", "Prefer `TypeError` exception for invalid type at line 43")
    b = mod.normalize("ruff", "src/x.py", "TRY004", "Prefer `TypeError` exception for invalid type at line 99")
    assert a == b
    c = mod.normalize("ruff", "src/y.py", "TRY004", "Prefer `TypeError` exception for invalid type")
    assert c != a


def test_fingerprint_parsers():
    sys.path.insert(0, str(Q))
    import importlib.util
    spec = importlib.util.spec_from_file_location("fingerprint", FP)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    ruff_lines = "src/a.py:43:9: TRY004 Prefer `TypeError` exception for invalid type\nsrc/b.py:5:1: F401 `os` imported but unused"
    parsed = mod.parse_ruff(ruff_lines)
    assert len(parsed) == 2 and parsed[0]["rule_id"] == "TRY004" and parsed[0]["file_path"] == "src/a.py"
    mypy_lines = 'src/a.py:10: error: Incompatible types [assignment]\nsrc/b.py:2: error: Missing return [return]'
    parsed_m = mod.parse_mypy(mypy_lines)
    assert len(parsed_m) == 2 and parsed_m[0]["rule_id"] == "assignment"
    gk = json.dumps([{"RuleID": "generic-api-key", "File": "tests/x.py", "Description": "d"}])
    parsed_g = mod.parse_gitleaks(gk)
    assert len(parsed_g) == 1 and parsed_g[0]["rule_id"] == "generic-api-key"


def test_fingerprint_compare_new_vs_existing():
    sys.path.insert(0, str(Q))
    import importlib.util
    spec = importlib.util.spec_from_file_location("fingerprint", FP)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    baseline = {"ruff": [{"fingerprint": "ruff|src/a.py|TRY004|prefer-typeerror-exception-for-invalid-type"}],
                "mypy": [], "gitleaks": []}
    current = {"ruff": [{"fingerprint": "ruff|src/a.py|TRY004|prefer-typeerror-exception-for-invalid-type"},
                        {"fingerprint": "ruff|src/new.py|F401|os-imported-but-unused"}],
               "mypy": [], "gitleaks": []}
    diff = mod.compare(baseline, current)
    assert diff["new"] == ["ruff|src/new.py|F401|os-imported-but-unused"]
    assert diff["resolved"] == []
    assert diff["existing"] == ["ruff|src/a.py|TRY004|prefer-typeerror-exception-for-invalid-type"]


def test_gitleaks_never_auto_accepted():
    sys.path.insert(0, str(Q))
    import importlib.util
    spec = importlib.util.spec_from_file_location("fingerprint", FP)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    baseline = {"ruff": [], "mypy": [],
                "gitleaks": [{"fingerprint": "gitleaks|tests/x.py|generic-api-key", "status": "baseline"}]}
    current = {"ruff": [], "mypy": [],
               "gitleaks": [{"fingerprint": "gitleaks|tests/x.py|generic-api-key", "status": "baseline"}]}
    diff = mod.compare(baseline, current)
    assert diff["review_required"], "gitleaks findings must always require individual review"


# --- Task 4: writer lock ---
def test_writer_lock_contention(tmp_path):
    holder = subprocess.Popen([sys.executable, str(LOCK), "acquire", "--name", "pyproject",
                               "--lock-dir", str(tmp_path), "--timeout", "30", "--hold"],
                              stdout=subprocess.PIPE, text=True)
    out = holder.stdout.readline()
    assert "ACQUIRED" in out, out
    second = run([sys.executable, str(LOCK), "acquire", "--name", "pyproject",
                  "--lock-dir", str(tmp_path), "--timeout", "1"])
    assert second.returncode != 0, "concurrent writer must be refused"
    assert "REFUSED" in second.stdout + second.stderr or second.returncode == 1
    holder.terminate()
    holder.wait(timeout=10)
    third = run([sys.executable, str(LOCK), "acquire", "--name", "pyproject",
                 "--lock-dir", str(tmp_path), "--timeout", "5"])
    assert third.returncode == 0, "lock must be reclaimable after holder exit (stale detection)"


def test_writer_lock_records_pid_and_start(tmp_path):
    r = run([sys.executable, str(LOCK), "acquire", "--name", "makefile",
             "--lock-dir", str(tmp_path), "--timeout", "5", "--record"])
    assert r.returncode == 0
    lockfiles = list(tmp_path.glob("*.lock"))
    assert lockfiles
    meta = json.loads(lockfiles[0].read_text())
    assert "pid" in meta and "start_utc" in meta
    rel = run([sys.executable, str(LOCK), "release", "--name", "makefile", "--lock-dir", str(tmp_path)])
    assert rel.returncode == 0
    # Phase 3.3 protocol: the lock file is never unlinked (never-unlink avoids
    # deleting another owner's lock); release is observed via status.
    st = run([sys.executable, str(LOCK), "status", "--name", "makefile",
              "--lock-dir", str(tmp_path)])
    assert json.loads(st.stdout)["held"] is False


def test_writer_lock_hash_before_after(tmp_path):
    f = tmp_path / "shared.toml"
    f.write_text("v1\n")
    r = run([sys.executable, str(LOCK), "acquire", "--name", "shared", "--lock-dir", str(tmp_path),
             "--timeout", "5", "--hash-file", str(f)])
    assert r.returncode == 0
    assert "sha256" in r.stdout.lower() or (tmp_path / "shared.lock").is_file()


# --- Task 2: CI command parity ---
def test_ci_parity_proposal_exists_and_matches_makefile():
    proposal = REPO / "docs" / "operations" / "ci_quality_v2_proposal.yml"
    assert proposal.is_file(), "CI unification proposal must be prepared (not applied to .github)"
    makefile = (REPO / "Makefile").read_text()
    prop = proposal.read_text()
    assert "pytest tests -o addopts=''" in makefile
    assert "pytest tests -o addopts=''" in prop, "proposal must reuse the exact local pytest invocation"
    assert "permissions" in prop, "proposal must keep permissions block"
    assert not (REPO / ".github" / "workflows").joinpath("quality_v2.yml").exists(), "no new workflow may be dispatched/created"


# --- Task 3: security survey ---
def test_security_survey_exists():
    survey = REPO / "docs" / "operations" / "SECURITY_TOOLING_SURVEY.md"
    assert survey.is_file()
    text = survey.read_text().lower()
    for tool in ("gitleaks", "semgrep", "bandit", "trivy"):
        assert tool in text


# --- Task 5: rollout template ---
def test_rollout_template_exists_and_non_destructive():
    tpl = REPO / "docs" / "operations" / "QUALITY_ORCHESTRATION_ROLLOUT.md"
    assert tpl.is_file()
    agents = (REPO / "AGENTS.md").read_text()
    assert "Read README.md" in agents, "existing AGENTS.md conventions must remain intact"


# --- existing-file protection ---
def test_v2_files_do_not_touch_shared_config(tmp_path):
    before = run(["git", "status", "--porcelain=v2", "--", "pyproject.toml", "uv.lock"]).stdout
    run([sys.executable, str(FP), "--selftest"])
    after = run(["git", "status", "--porcelain=v2", "--", "pyproject.toml", "uv.lock"]).stdout
    assert before == after
