"""V3 acceptance tests: git sync/divergence detection, incremental testing,
make all target, failure diagnosis. TDD: written before implementation.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SYNC = REPO / "scripts" / "quality" / "git_sync.py"


def run(cmd, cwd=REPO, timeout=60, **kw):
    return subprocess.run(cmd, cwd=str(cwd), capture_output=True, check=False,
                          text=True, timeout=timeout, **kw)


def _load():
    import importlib.util
    spec = importlib.util.spec_from_file_location("git_sync", SYNC)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# --- Task 6: git synchronization ---
def test_git_sync_module_exists():
    assert SYNC.is_file()


def test_classify_status():
    mod = _load()
    porcelain = ("1 .M N... 100644 100644 100644 h h pyproject.toml\n"
                 "? scripts/quality/new.py\n"
                 "1 A  N... 100644 100644 100644 h h staged_new.py\n")
    c = mod.classify_status(porcelain)
    assert c["unstaged"] == ["pyproject.toml"]
    assert c["untracked"] == ["scripts/quality/new.py"]
    assert c["staged"] == ["staged_new.py"]


def test_divergence_math():
    mod = _load()
    d = mod.parse_ahead_behind("0\t0")
    assert d == {"ahead": 0, "behind": 0}
    d2 = mod.parse_ahead_behind("3\t1")
    assert d2 == {"ahead": 3, "behind": 1}


def test_duplicate_patch_id_detection():
    mod = _load()
    # two identical patch bodies -> one duplicate group
    body = "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n"
    dupes = mod.find_duplicate_patches([body, body, body + "extra\n"])
    assert len(dupes) == 1 and len(dupes[0]) == 2


def test_git_sync_selftest_json(tmp_path):
    r = run([sys.executable, str(SYNC), "--selftest", "--json"])
    assert r.returncode == 0, r.stderr
    d = json.loads(r.stdout)
    assert d["selftest"] == "ok"


def test_git_sync_reports_divergence_on_real_repo():
    r = run([sys.executable, str(SYNC), "--repo", str(REPO), "--json", "--no-fetch"])
    assert r.returncode == 0, r.stderr
    d = json.loads(r.stdout)
    assert "ahead" in d["divergence"] and "behind" in d["divergence"]
    assert d["head"].startswith(("0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "a", "b", "c", "d", "e", "f"))
    assert isinstance(d["status"]["untracked"], list)


# --- Task 5: make all + incremental + diagnose ---
def test_makefile_has_all_incremental_diagnose():
    mf = (REPO / "Makefile").read_text()
    assert "all:" in mf
    assert "test-incremental:" in mf
    assert "diagnose:" in mf
    assert ".PHONY" in mf and "all" in mf


def test_incremental_uses_last_failed():
    mf = (REPO / "Makefile").read_text()
    # diff-based incremental testing delegates to pytest cache (--lf), no new deps
    assert "--lf" in mf
