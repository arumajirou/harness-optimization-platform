# Reliability v5 — live-path closure (PR #67)

Baseline HEAD: `4d52e40192786719b6f5f3baa815dd6a0557f8ee`.
AHE pinned revision: `f61cb148fb4068677a16e45a973f29ce197d95ad` (remote main at audit).
Production Hermes files (`~/.hermes/**`, `~/.local/share/loto-forecast-agent/**`)
were inspected read-only and **not modified**.

## V5-01 — real hook cause (determined, not MAX_BLOCKS alone)

Registration: `~/.hermes/config.yaml` `hooks.pre_verify` →
`~/.hermes/agent-hooks/loto_pre_verify.py` (timeout 5, no `fail_closed`) →
`~/.local/share/loto-forecast-agent/hooks/loto_stop_core.py:should_continue`.

Root causes, in order:

1. **Identity is session-only.** State lookup falls back
   `LOTO_RUN_STATE` env → `/tmp/*-state-{session_id}.path` → `{cwd}/RUN_STATE.json`.
   No `project_id`/`repo_root`/Task/commit binding, so a LOTO `RUN_STATE.json`
   (or a leaked env var) can drive a HOPT session. Counter file
   `/tmp/loto-agent-stop-{sid}.json` is likewise keyed only by `session_id`
   (fallback `unknown` = one global counter for all sessions).
2. **Signature is too weak.** `signature()` hashes only
   `status/current_phase/updated_at/phases`; any `updated_at` churn re-notifies
   even when the pending set and evidence are unchanged.
3. **Two caps, neither evidence-based.** `loto_pre_verify` stops at
   `extra.attempt>=3`; `should_continue` stops at `MAX_BLOCKS=6` and suppresses
   only when `stop_hook_active` and signature is unchanged. `pre_verify` fires
   per turn, so 20 notifications is reachable without any progress guard tied
   to verification evidence.
4. **No hook log existed** at audit time (no `/tmp/loto-agent-stop-*`, no hook
   log directory), so the 20-event trace could not be reconstructed from logs;
   the mechanism above is the evidence-backed explanation. No production
   change was made to obtain logs.

## V5-02 — Hook Bridge (fixed)

`scripts/quality/hook_bridge.py`: argv-only allowlist execution
(`python/python3 -m pytest|optimizer_platform.*`, read-only `git`,
`sha256sum`, `sleep`), `shell=False`, own process group, bounded output
pumps with killpg on timeout/overflow, real exit codes. Missing verifier,
missing identity, allowlist violation, runner exception, non-zero exit, or
timeout is fail-closed (`action: blocked`, CLI rc=2). The old
`lambda: {"rc": 0}` / `no-verifier` PASS paths are deleted.

## V5-03 — Evidence identity (fixed)

`scripts/quality/evidence_store.py` schema v2 requires
`repository, project_id, task_id, commit_sha, source_tree_hash,
dirty_identity, dependency_hash, environment_hash, command_hash,
policy_version` plus a real integer `exit_code`. Replay requires
`schema_version==2`, exact inputs, `status==PASS`, `exit_code==0`, and a
matching `evidence_hash`. Legacy v3/v4 records are preserved and readable
only via `load_legacy()`; a top-level `head` disagreeing with nested
`v4.head` returns `None` (fail-closed). Same HEAD with a changed
`source_tree_hash` never replays.

## V5-04 — Convergence (repo-side, isolated)

`handle_notification` with full identity: 20 duplicate notifications run
verification once (19 `replay`, 0 extra runs); a different `project_id`
does not share evidence. The production hook still needs migration to this
identity contract — recorded as a candidate, not applied.

## V5-05 — Pinned AHE (fail-closed)

`worker_bridge.py`: `AHE_PINNED_REVISION` fixed; `AHE_SRC` is mandatory
(no personal default path); git HEAD must equal the pin (or
`AHE_REVISION` attests it when no `.git`); API shape is checked
(`H5CompatibleWorkerAdapter`, `WorkerRequest`, `WorkerSupervisor`,
`CheckpointStore`, `IndependentVerifier`). Absent/mismatched AHE raises
`AHEBlockedError` — the local checkout (`671f73f…`, pin object absent) is
therefore BLOCKED, not skip-as-success. AHE execution now also requires
`IndependentVerifier().verify(...).passed` (acceptance verdict, not
existence).

## V5-06 — Supervisor wiring (connected)

`supervisor.py` CLI (`start/resume/dry-run/status/stop/approval-report`)
binds manifest `ahe_argv` tasks to `worker_bridge` (BLOCKED rc=2 on pin/API
failure) and evaluates `WorkerResponse` + task criteria. New `approve`
subcommand persists an auditable approval in the checkpoint; resume
accepts a cleared gate only when `approval_state` records it.

## V5-07 — Compression / resume

Supervisor checkpoint (version 2, atomic replace) already persists
`denominator`, `completed`, `failure_signature`, `approval_state`,
`manifest_sha256`, `graph_sha256`, `repo_sha`, goal state. V5-08 proves
resume in a **new process** from that checkpoint. Context-guard plugins
(Hermes/OpenCode) were inventoried in the fact-check; a live compaction
event in an isolated Hermes run was NOT_RUN (no production hook changes
authorized).

## V5-08 — Real CLI 20-task run

`tests/unit/modules/test_audit_v5.py::test_v5_08_cli_twenty_tasks_stop_and_resume_new_process`
runs the real supervisor CLI in subprocesses: 5 roots, 12 dependent mids,
flaky (fail-once), approval-gated, leaf = 20 tasks. First run:
`STOP_APPROVAL_PENDING` (19/20). `approve` via CLI, then `resume` in a new
process: `STOP_COMPLETE` (20/20). Real `Subprocess Adapter`
(`_bounded_subprocess`) throughout; no real LLM, so model E2E is NOT_RUN.

## V5-09 — Verification

RED first: `test_audit_v5.py` failed on import (missing `IDENTITY_FIELDS`)
before implementation. GREEN: 60 passed across
`test_audit_v5/v4/v3/test_reliability_repair`. Full regression, ruff, mypy
results are recorded in `results/reliability-v5/ACCEPTANCE_MATRIX.json`
with honest NOT_RUN entries (independent judge, live model, live hook E2E,
GPU). `mypy` has one pre-existing error in `supervisor.py` (present on the
baseline, line-shifted only).

## V5-10 — Delivery

PR #67 is reused; only the changed files above are staged. The 4 unresolved
review threads (Codex P1/P2 on `supervisor.py`, `writer_lock.py`,
`goal_run.py`, `goal_checkpoint.py`) are addressed by the pre-existing
bounded-drain / descendant-reap / ledger-before-send / criteria-rebind
fixes already on this branch plus the V5 identity/pin wiring; threads are
left unresolved for the reviewer (outdated, not auto-resolved).

NOT_RUN (unchanged): live model E2E, GPU, production hook E2E,
independent judge.
