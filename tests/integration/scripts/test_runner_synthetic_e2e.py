"""UDEO v3.1 §7 end-to-end acceptance: short synthetic campaign.

Covers, in one flow: normal completion -> transient failure with bounded
retry -> permanent failure cascading to dependents while independent tasks
continue -> checkpoint resume with cache reuse -> input-change
invalidation -> evidence verify -> final report. No production GPU, no
production assets touched (tmp dirs only).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "scripts"))

import udeo_campaign as uc  # noqa: E402


def _task(tid, cmd, deps=(), **kw):
    d = {"id": tid, "batch": "B01", "deps": list(deps), "command": cmd,
         "resources": {"cpu": 1}, "timeout": 30, "retry": kw.pop("retry", 1),
         "acceptance": kw.pop("acceptance", {"type": "exit_code", "value": 0})}
    d.update(kw)
    return d


def _manifest(tmp_path: Path) -> dict:
    marker = tmp_path / "b_marker"
    counter = tmp_path / "counter"
    return {
        "campaign_id": "synthetic-e2e",
        "fixed_sha": "0" * 40,
        "resource_policy": {"cpu_max": 4},
        "tasks": [
            _task("A", f"echo x >> {counter} && echo ok-A"),
            _task("B", f"if [ -f {marker} ]; then echo ok-B; else touch {marker}; exit 124; fi",
                  deps=["A"], retry=3),
            _task("C", "exit 1", deps=["B"]),
            _task("D", f"echo y >> {counter} && echo ok-D"),
            _task("E", "echo ok-E", deps=["C"]),
        ],
    }


def test_synthetic_campaign_end_to_end(tmp_path):
    m = _manifest(tmp_path)
    state = tmp_path / "state"
    counter = tmp_path / "counter"

    # Phase 1: normal + transient-retry + permanent failure + cascade + independence
    rc = uc.run_campaign(m, state_dir=state, dry_run=False, only=None,
                         runner_lock_holder=None, retry_sleep=0.0)
    assert rc == 1
    done = json.loads((state / "progress.json").read_text())["done"]
    assert done["A"] == "VERIFIED"
    assert done["B"] == "VERIFIED", "bounded retry must recover transient failure"
    assert done["C"] == "FAILED_WITH_EVIDENCE"
    assert done["D"] == "VERIFIED", "independent task continues"
    assert done["E"] == "BLOCKED"
    b_res = [json.loads(l) for l in (state / "task_results.jsonl").read_text().splitlines()
             if json.loads(l)["task_id"] == "B"][0]
    assert b_res["attempts"] == 2
    count_after_p1 = counter.read_text()

    # Phase 2: checkpoint resume; C command fixed (input change => invalidation),
    # A/B/D unchanged => cache reuse (no re-execution), E now unblocked.
    m["tasks"][2]["command"] = "echo ok-C"
    rc = uc.run_campaign(m, state_dir=state, dry_run=False, only=None,
                         runner_lock_holder=None, retry_sleep=0.0)
    assert rc == 0
    done = json.loads((state / "progress.json").read_text())["done"]
    assert done["C"] == "VERIFIED"
    assert done["E"] == "VERIFIED"
    assert counter.read_text() == count_after_p1, "cached tasks must not re-execute"
    kpi = json.loads((state / "kpi.json").read_text())
    assert kpi["cache_hits"] >= 3

    # Phase 3: evidence verify + final report (runner-side, no LLM)
    assert uc.main(["verify", "--state", str(state)]) == 0
    import io
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert uc.main(["report", "--state", str(state)]) == 0
    rep = json.loads(buf.getvalue())
    assert rep["statuses"]["VERIFIED"] == 5
    assert "FAILED_WITH_EVIDENCE" not in rep["statuses"]
    assert "BLOCKED" not in rep["statuses"]
    assert rep["kpi"]["subprocess_launches"] >= 5