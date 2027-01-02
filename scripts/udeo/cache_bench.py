#!/usr/bin/env python3
"""UDEO v2.0 §5 CACHE BENCHMARK — EvidenceStore cold/warm/changed/corrupted probes.

Uses the repository's own scripts/quality/evidence_store.py (identity-bound
evidence cache, SCHEMA_VERSION=2). Verifies:
- cold record stores, warm replay returns identical evidence (hit)
- changed command_hash -> different key -> miss (no false reuse)
- corrupted/tampered store -> fail-closed None, never fabricated PASS
"""
import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, "/mnt/e/env/harness/worktrees/hop-main-baseline-20270102/scripts/quality")
from evidence_store import EvidenceStore

BASE_INPUTS = {
    "repository": "udeo-v2-bench", "project_id": "p", "task_id": "t",
    "commit_sha": "2d68dde", "source_tree_hash": "abc", "dirty_identity": "clean",
    "dependency_hash": "lock1", "environment_hash": "env1",
    "command_hash": "cmd1", "policy_version": "v2",
}
results = {}
with tempfile.TemporaryDirectory() as td:
    store = EvidenceStore(Path(td) / "store")
    ev = {"exit_code": 0, "stdout_sha": "x"}

    t0 = time.perf_counter(); store.record(BASE_INPUTS, ev); results["cold_record_s"] = round(time.perf_counter() - t0, 6)

    t0 = time.perf_counter(); got = store.replay(BASE_INPUTS); results["warm_replay_s"] = round(time.perf_counter() - t0, 6)
    results["warm_hit_identical"] = got == ev

    changed = dict(BASE_INPUTS, command_hash="cmd2")
    results["changed_input_miss"] = store.replay(changed) is None

    # tamper: corrupt the stored evidence hash path (flip a byte in the JSON)
    files = list(store.root.rglob("*.json"))
    results["corrupted_fail_closed"] = None
    if files:
        f = files[0]
        payload = json.loads(f.read_text())
        payload["evidence_hash"] = "0" * 64  # tampered hash
        f.write_text(json.dumps(payload))
        try:
            results["corrupted_fail_closed"] = store.replay(BASE_INPUTS) is None
        except Exception:  # noqa: BLE001 — any store error means fail-closed; result recorded, not swallowed
            results["corrupted_fail_closed"] = True  # exception == fail-closed
    # legacy record must never auto-replay as PASS (fresh store)
    store2 = EvidenceStore(Path(td) / "store2")
    store2.root.mkdir(parents=True, exist_ok=True)
    (store2.root / f"{store2._key(BASE_INPUTS)}.json").write_text(
        json.dumps({"head": "v3", "evidence": {"exit_code": 0}}))
    results["legacy_never_pass"] = store2.replay(BASE_INPUTS) is None

print(json.dumps(results, indent=2))