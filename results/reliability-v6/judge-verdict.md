# Independent Judge verdict (TASK 2)

Session: ses_d30d877a8ffeWX98EkKH0sFKfq (separate OpenCode session, read-only audit).
Brief: fixed SHA dca9765786fe83f168c02dcd05bc48a0d427d64a / tree 79ceee17... / parent 4d52e401...

---

# Independent Audit — PR #67 (arumajirou/harness-optimization-platform)

All checks run read-only against local worktree at `2c7e58a1` (tree `79ceee17`, parent `4d52e401`) + remote `gh`/`git ls-remote`.

| # | Area | Verdict | Evidence |
|---|------|---------|----------|
| 1 | EvidenceStore identity/legacy/tamper | **PASS** | `validate_inputs` requires all 10 identity fields non-empty (`evidence_store.py:202-215`); replay gates on `schema_version==2`, exact inputs, `exit_code==0`, recomputed `evidence_hash` (`:276-294`); corrupt JSON → None; `load_legacy` head-mismatch → None (`:325-326`); tests v5_03/v4-f04 pass |
| 2 | Hook Bridge no-synthetic-PASS | **PASS** | Old `lambda: {"rc": 0}` deleted (diff L523-525); allowlist + metachar rejection (`hook_bridge.py:381-396`); timeout→rc=124, overflow→killpg (`:64,:82`); no-verifier/missing-identity/exception/non-int-exit all → `blocked`, CLI rc=2 (`:480-541`); tests pass |
| 3 | Supervisor checkpoint/approval/drain | **PASS** (🟡 defect D1) | Version-2 + pid-alive + denominator + manifest/graph-hash + per-task field checks (`supervisor.py:138-179`); `approve` persists `approval_state` + saves (`:590-605`); reload honors cleared gate only via `approved:{tid}:` match (`:172-173`); bounded pump/killpg/join (`:388-433`) |
| 4 | Worker Bridge pin/drift/verdict | **PASS** | `AHE_PINNED_REVISION` + HEAD-equality or `AHE_REVISION` attestation (`worker_bridge.py:24,38-53`); `_check_api` hasattr+signature drift check (`:56-69`); acceptance = `exit_code==0 AND report.passed`, verifier exception → False (`:124-132`); local checkout `671f73f` ≠ pin, pin object absent → tests assert BLOCKED, pass |
| 5 | Checkpoint/compaction restore | **CONCERN** | Supervisor save/load atomic + identity-bound (verified above); `goal_checkpoint.py` untouched by PR; `compaction_e2e.py`/`test_v6_compaction.py` are **untracked** (not in commit); marker self-written by test; 2/14 items hardcoded True (`compaction_e2e.py:124-125`) |
| 6 | AHE fail-closed | **PASS** | `AHEBlockedError` on missing src/HEAD mismatch/no attestation/drift; `main()` catches → `BLOCKED` rc=2 (`supervisor.py:639-643`); old `skipif` removed; test_v5_06 real-CLI rc=2 passes |
| 7 | Security boundaries | **PASS** (🟡 D2, 🔵 D3) | `shell=False` + argv allowlists in supervisor/hook_bridge; sanitized env (`supervisor.py:376-378`); evidence keys sha256 (no traversal); bandit: no new Medium vs baseline (changed files 1=1; src+scripts 9=9); gitleaks 5 findings all in files/commits untouched by PR |
| 8 | Failure propagation/retry | **PASS** | `retries+=1` + `failed_isolated`, ready-filter `retries<max_retries`, broad-exception isolation (`supervisor.py:548-551,465-470`); `fail_once` fails first call only (`ops_probe.py:22-25`); v5_08 asserts 19/20 → approve → resume → 20/20, passes |
| 9 | Process cleanup | **PASS** | `start_new_session=True` + `killpg` on timeout/overflow in both runners (`supervisor.py:398,413`; `hook_bridge.py:51,64,82`); `proc.wait` reaps, threads joined with timeout; best-effort edge only |
| 10 | E2E realism | **PASS** v5 / **CONCERN** v6 | `test_v5_08` runs real supervisor CLI in subprocesses with real ops_probe/checkpoints/new-process resume — not lambda mocks; `test_v5_04` lambda is a replay-count stub (real runner covered by v5_02); v6 compaction marker is self-attested (see #5) |
| 11 | GitHub evidence integrity | **PASS** | `git ls-remote`: branch + `refs/pull/67/head` = `dca97657` ✓; PR #67 OPEN, headRefOid `dca97657` ✓; CI run 53077719456 `success` headSha `dca97657` ✓; local tree `79ceee17` == claimed ✓; local parent == `4d52e401` ✓ |

**Claim re-verification:** targeted 60/60 passed ✓ · full regression `PYTHONPATH=src pytest tests --ignore=tests/e2e` RC=0 ✓ · ruff clean on all changed files ✓ · supervisor mypy error pre-existing (baseline L341 → head L351, same union-attr) ✓ · AHE unpinned → BLOCKED ✓.

## Overall verdict: **PASS** (with concerns — no blocking defects)

### Concrete defects / claim inaccuracies

- **D1 🟡 `supervisor.py:602`** — `approval_state` is a single string: a second `approve` overwrites the first, and on reload the first task's cleared approval fails the `approved:{tid}:` check → `SupervisorError`. Only single-gate manifests are tested (v5_08 has 1 gate). Multi-gate manifests break on resume.
- **D2 🟡 `worker_bridge.py:93`** — manifest `ahe_argv` is executed via `subprocess.run(argv)` with **no allowlist/metachar validation**, unlike `supervisor._validate_command` / `hook_bridge.validate_argv` (RP-03 inconsistency; test_v5_06's own manifest uses `-c pass`, which a `command` would reject).
- **D3 🔵 `hook_bridge.py:50`** — runner inherits full parent env (no sanitization like `supervisor.py:376`), and stdout/stderr (≤64KB) are persisted into evidence — secret-into-evidence leakage path if verifier output contains credentials.
- **D4 🔵 claim inaccuracy (mypy/bandit)** — mypy on *changed files* has **3 new errors** in `hook_bridge.py:52,72,73` (`bufs` var-annotated, 2× `fileno` union-attr) besides the 1 pre-existing supervisor error; "Medium=2" not reproducible in any scope I measured (1 on changed files, 9 on src+scripts — baseline-equality holds regardless). Project-gate mypy (`src` only) is 111=111, so not gate-breaking.
- **D5 🔵 `compaction_e2e.py:124-125`** — `compaction_event_detected` / `external_memory_reload` unconditionally True; marker is written by the test itself. Both v6 files are untracked — not part of PR #67's commit; do not count them as delivered evidence.
- **D6 ❓ `evidence_store.py:255`** — `evidence_hash` is unkeyed SHA-256: detects corruption/rollback, not deliberate tampering (attacker can recompute). No HMAC/signature — acceptable only if evidence dir is trusted.