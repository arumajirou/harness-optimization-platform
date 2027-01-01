# TEST_REPORT — runtime_reliability (feat/runtime-reliability-20270101, 2027-01-01 更新)
- Suite: `tests/unit/modules/test_runtime_reliability.py` — **61 tests, CPU-only** (v1.0: 30 + gap closure 11 + judge round-1 repair 6 + authority 11 + judge round-2 repair 3)。
- TDD: gap 追加 11 は RED 確認 (ModuleNotFoundError / LeaseHeldError) → GREEN。Judge round-1 修復 6 は RED 5 確認 (holder_probe/heartbeat/persistence/evidence-escape) → GREEN 47/47。Judge round-2 修復 3 は RED 確認 (ImportError `_parse_starttime` / release 後 `p.exists()` 偽) → GREEN 61/61。
- 実測 (2027-01-01, 直接実行・pipe 通過なし):
  - target suite: `uv run --extra dev python -m pytest tests/unit/modules/test_runtime_reliability.py -q` → exit 0
  - フル回帰: `uv run --extra dev python -m pytest -q` → exit 0
  - ruff check → "All checks passed!" exit 0
  - mypy (12 files) → "Success: no issues found" exit 0
- v1.0 内訳: RED (collection error) → GREEN 30/30。
- Mission §7 coverage map (更新): 正常ロード/アンロード = state machine + protection; 192K/512K identity = identity tests; adapter sha / context mismatch = identity tests; router mismatch = reconciliation drift; GPU lease 競合/stale/PID再利用/fail-closed = lease tests; **boot id 変更 = previous-boot reclaim tests (新規)**; Active/Streaming unload 拒否 + drain anomaly + **lease 必須 guarded_unload (新規)** = protection tests; **health false positive = readiness tests (新規)**; router/basalt 停止 = boot coordinator tests (simulation, router_down 個別テスト新規); API timeout = state path + retry budget (characterization 新規); WSL/system boot = lease boot_id + RCA-B/C 実測; **SIGTERM/SIGQUIT 区別 = signals tests (新規)**; retry limit/circuit breaker/duplicate recovery = loopguard tests; **recovery crash/rollback/persistence = persistence tests (新規)**; config drift = reconciliation tests; **audit integrity = evidence manifest tests (新規)**; **GPU Lease Authority (flock 排他/generation/fail-closed/race/audit) = authority tests (v1.2 新規 11)**; **holder probe /proc パース + release inode 保持 = cycle-2 tests (新規 3)**; secret leakage = gitleaks (SECURITY_REPORT)。
- GPU 実機テスト: NOT_RUN — 承認ゲート (§7 明示)。

## Runtime Recovery V5 reassessment — 2027-01-02

| Command | Result |
|---|---|
| Focused runtime/evidence/readiness/thinking suite at `8d3505340729d5ed4b30ffcfb96c5c6dd1600bc9` | exit 0; 145 passed; 5.11 s |
| Full repository pytest at `8d3505340729d5ed4b30ffcfb96c5c6dd1600bc9` (`timeout 180s`, fail-fast) | exit 0; 1434 passed, 5 skipped, 3 existing PytestUnknownMarkWarning; 96.43 s |
| Earlier non-fail-fast post-commit attempt | interrupted with exit 130 after failure/error progress markers; no summary, treated as inconclusive. Immediate bounded fail-fast rerun passed all tests. |
| Changed-scope Ruff | exit 0; all checks passed |
| Changed-scope mypy (boot/evidence/reconciliation; mypy + cryptography env) | exit 0; 3 source files |
| Repository Ruff | exit 1; 215 findings, no changed-scope findings |
| Repository mypy (`mypy src`, tool env with cryptography) | exit 1; 114 errors across 21 source files, no changed-scope errors |
| `uv lock --check` | exit 0 |
| `cd docs/runtime-reliability && sha256sum -c SHA256SUMS` + `verify_manifest(Path('docs/runtime-reliability/SHA256SUMS'))` | exit 0; 27 entries OK; result `[]` |
| Changed-file Gitleaks scan (`--no-git --redact`) | exit 0; 0 findings across 20 files changed from the fixed starting SHA |
| Whole-repository Gitleaks scan (`--no-git --redact`) | exit 1; 4 baseline findings in unchanged catalog/test-fixture/generated-pyc paths; no changed-file finding |
| `pip-audit` availability | unavailable; module and CLI absent |

F18 authenticated-manifest tests: **13 passed**. F23 worker regressions cover normal return, callback exception/retry, timeout of a permanently blocked callback, cancellation, worker crash, cleanup/no child leak, repeated timeout/recovery, and failed-reap reporting. On tested commit `8d3505340729d5ed4b30ffcfb96c5c6dd1600bc9`, the 150 ms timeout probe ran five times; elapsed values were 0.1576, 0.1533, 0.1524, 0.1529, and 0.1527 s (maximum **0.1576 s**). This is ordinary CPU process behavior, not a universal guarantee against uninterruptible kernel tasks or process-group escape; F23 remains BLOCKED for that universal guarantee.

F01 now has a real two-process contention regression using `spawn`, `Barrier`, and `Queue`; exactly one process acquired while the other timed out with `LeaseHeldError`. Full model identity tests cover client adapter and router engine drift plus missing identity evidence. No GPU tests were run.


## PR #69 CPU acceptance run — 2027-01-01

| Command | Result |
|---|---|
| `rtk proxy uv run --extra dev python -m pytest -o addopts='' -q` | exit 0; 1409 passed, 5 skipped, 3 pre-existing PytestUnknownMarkWarning; 109.29 s |
| focused runtime reliability + thinking request control | exit 0; 111 passed before final heartbeat-token addition |
| runtime reliability focused after heartbeat-token fix | exit 0; 99 passed |
| targeted unload/release concurrency regression | RED before mutex; GREEN after mutex |
| targeted forged-heartbeat-token regression | RED before fix; GREEN after full holder identity check |
| changed-scope Ruff | exit 0 |
| changed-scope mypy | exit 0, 14 source files |
| repository Ruff | exit 1, 215 findings across existing repository files |
| repository mypy | exit 1, 112 errors in 19 files |
| `uv lock --check` | exit 0 |
| `pip-audit` | unavailable (command not installed) |

The focused run before the final regression had 111 passed; final full suite includes the added heartbeat regression. Coverage CLI was unavailable in the environment; no coverage percentage is claimed. GPU/CUDA tests were not run.

## Boot-order reassessment — 2027-01-02

- F14 regression: prior code accepted a one-step caller-defined sequence (RED, exit 1). Fixed code rejects it and requires the canonical nine checks in exact order.
- `PYTHONPATH=src python -m pytest tests/unit/modules/test_runtime_reliability.py -q`: 100 passed, exit 0.
- Changed-scope Ruff and mypy: exit 0. Repository-wide Ruff: exit 1, 215 findings.
- Full suite is blocked in this sandbox: the first contract test cannot bind a loopback socket (`PermissionError: Operation not permitted`). A non fail-fast run also produced failures/errors and stalled; it was interrupted. No full-suite pass is claimed.
- Independent read-only Judge reviewed this diff: P0=0, P1=0; synchronous callback timeout remains P2.
- Automatic PR CI on remote head `e5cbc96057082af3297cde5859350e57dcb7ee49`: run `53158135959`, test `164612309057` and oss-contract `164612309421`, both success.

## Final remote CI readback — 2027-01-02

- Normal fast-forward push: exit 0; remote branch and PR #69 head both read back as `9db9fdc95ebb882b33edee39586228bb74ef7e43`.
- Automatic PR CI run `53164213112`: conclusion `success`; `test` job `164631432074` success; `oss-contract` job `164631431756` success. No workflow was manually started or rerun.
- The evidence-only commit changes no code. The tested implementation SHA remains `8d3505340729d5ed4b30ffcfb96c5c6dd1600bc9`.
