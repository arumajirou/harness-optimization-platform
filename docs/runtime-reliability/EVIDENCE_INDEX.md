# EVIDENCE_INDEX — Runtime Reliability Platform (UATEP v1.3)

証跡の所在・取得方法・完全性検証手順の一覧。ハッシュの正本は `SHA256SUMS`（本ディレクトリ）。

## 1. リポジトリ内証跡 (docs/runtime-reliability/)

| ファイル | 内容 | 検証方法 |
|---|---|---|
| 設計・監査文書群 (SPEC/ARCHITECTURE/RCA/SECURITY/PERFORMANCE ほか) | 設計・監査・復旧・テスト報告 | `sha256sum -c SHA256SUMS` |
| GPU_LEASE_AUDIT.md | ライブ lock 監査実測 (3 判定) | 文書内コマンドの読み取り再実行 |
| GPU_LEASE_MIGRATION.md | 単一 authority 設計 + BLOCKED 根拠 | 同上 |
| GATEWAY_RECOVERY.md | 根本原因 (VERIFIED) + 修復候補 (未適用) | journalctl 読み取り |
| LOAD_UNLOAD_LOOP_REPORT.md | 19214 churn 実測 (18:44-18:47) + 不介入宣言 | ss/journal 読み取り再実行 |
| TEST_REPORT.md | 61 tests・coverage map・exit code | pytest 再実行 |
| CHECKPOINT.md / TASK_DAG.json | 進行記録・固定分母進捗率 | 実 diff と照合 |
| FINDINGS_REGISTER.csv | 全ラウンド所見 12 件 (P0-P3 分類) | Judge 出力と照合 |
| GPU_BENCH_PLAN.md | GPU ベンチ実行計画 + Manifest (NOT_RUN) | — |
| INDEPENDENT_JUDGE_FINAL.md / FINAL_ACCEPTANCE_REPORT.md | 最終受入 | Judge 出力原文と照合 |

## 2. Judge 証跡 (セッション外部・読み取り専用)

| ラウンド | HEAD | 出力 | 結果 |
|---|---|---|---|
| Round 1 | 71d5de0 | /mnt/e/huggingface/tmp/opencode/rr-judge-output2.txt | PASS_WITH_FINDINGS (Major 1 + Minor 7) |
| Round 2 | 7dffa3c | /mnt/e/huggingface/tmp/opencode/rr-judge-output3.txt (JUDGE_EXIT=0) | PASS_WITH_FINDINGS (P0/P1=0, Minor 5) |
| Round 3 | 8fa9e36 | /mnt/e/huggingface/tmp/opencode/rr-judge-output4.txt | [完了後記載] |

プロンプト: rr-judge-prompt-r2.txt / rr-judge-prompt-r3.txt。Judge は実装担当と別セッション・読み取り専用制約。

## 3. 実行ログ

- `var/runs/runtime-reliability-completion-20270101/RUN_LOG.md`（gitignore 配下・参考、コミット対象外）

## 4. Git 証跡

- base origin/main `a46bac6`（不変確認済み）
- feature branch: 53e7e91 → 71d5de0 → 8d6b4a7 → 7dffa3c → 8fa9e36（fast-forward のみ、force-push なし）
- PR #69: OPEN / MERGEABLE、head = remote HEAD（readback 一致）
- canonical checkout `/mnt/e/env/harness/harness-optimization-platform` 非接触

## 5. 完全性検証手順（再現可能）

```bash
cd docs/runtime-reliability
sha256sum -c SHA256SUMS                     # 全 entry OK
uv run --extra dev python -c "from pathlib import Path; from optimizer_platform.modules.runtime_reliability.evidence import verify_manifest; print(verify_manifest(Path('SHA256SUMS')))"   # → []
```

## 6. 正直記録（未実施・拒否事項）

- GPU 実機テスト/ベンチ: NOT_RUN（承認ゲート・保護スタック無停止必須）→ GPU_BENCH_PLAN.md
- 本番移行 (lease 統合・Gateway unit 適用・Agent 配線): BLOCKED（承認ゲート）
- dependency audit (pip-audit): TOOL_UNAVAILABLE（未インストール）
- check_docs.py: exit 1 — missing 6 件は docs/adr・docs/superpowers の base 系譜既存負債（ミッション文書外）

## 7. F18/F23 and review reassessment — 2027-01-02

- `EVIDENCE_AUTHENTICATION.md`: canonical Ed25519 manifest format, detached signatures, external key trust, rotation/revocation, expected inventory and anti-rollback requirements. The API and negative tests use ephemeral test keys only. Production key and trust-store provisioning are NOT_RUN.
- `tests/unit/modules/test_runtime_evidence_auth.py`: modified artifact/manifest/signature, wrong key, missing signature/artifact, signed-entry removal, external inventory omission, older replay, untrusted/revoked keys, rotation, and unsigned-mode refusal.
- `BOOT_RECOVERY_SPEC.md`: spawn worker lifecycle and F23 constraints. Five timeout measurements at configured 0.15 s had max elapsed 0.1576 s on tested commit `8d3505340729d5ed4b30ffcfb96c5c6dd1600bc9`; this is an environment measurement, not a universal hard-real-time guarantee.
- Remote PR #69 thread inventory: 33 total; 31 unresolved (8 current, 23 outdated), 2 resolved. Current 8 are F01/F15/F16/F17/F21/F25/F26/F29. No thread was resolved or dismissed during this reassessment.
- GitHub PR metadata readback matches fixed HEAD `1b046143947383ec05194da12f5b9f1137f9a6ab`. SSH read is blocked by system config mode 777; `gh auth status` reports the existing token invalid. HTTPS readback and `git push --dry-run` succeeded; the dry run made no remote update. Actual push is pending.
- Rollback review: preserve branch/PR/worktree by default; any remote branch deletion or worktree removal requires explicit approval and a verified backup. The separate Judge confirmed the plan.
- Current local manifest verification after regeneration: 27 unique entries, all `sha256sum -c` checks OK; `verify_manifest(Path('docs/runtime-reliability/SHA256SUMS'))` returns `[]`. The manifest includes `EVIDENCE_AUTHENTICATION.md`. This SHA256 manifest proves integrity only; it does not replace production signature/trust-anchor provisioning.
- `FINDINGS_REGISTER.csv` has 49 records and 36 unique runtime finding IDs; two F01 rows are retained because the source register contained a separate duplicate F01 review entry. The pre-existing concatenated N4/F01 row boundary is now split so every CSV record parses without extra fields. All F rows include the current full-suite command, exit code, report path and independent Judge reference.

## PR #69 continuation evidence — 2027-01-01

- Review register: `FINDINGS_REGISTER.csv` (all 33 inline PR comments and three additional findings).
- Fixed denominator and phase status: `TASK_DAG.json` current_run (42 tasks).
- Latest full CPU run: `TEST_REPORT.md` (1409 passed, 5 skipped, 3 warnings; exit 0; 109.29 s).
- Security/dependency findings: `SECURITY_REPORT.md`.
- Production call path classification: `RUNTIME_INTEGRATION_MATRIX.md`.
- Independent adversarial review: `INDEPENDENT_JUDGE_FINAL.md`.
- Acceptance, residuals, and delivery gates: `FINAL_ACCEPTANCE_REPORT.md`.
- Initial SHA: `ca502f3f7ce06d6d8b05b06b963732fe9d748bee`. Final commit and remote/Actions evidence are pending.

Repair commit: `d0d782a85621469c101f70ad48a662229a2a50e1`. The required local branch name is preserved. Remote push and automatic PR checks remain pending.

PR #69 automatic CI evidence: run `53154182366` on `fe2e6b07475e10c96c129da581dbab0102d29e04`, both required jobs passed (IDs `164599956743`, `164599956466`).

Final implementation CI: run `53154507609`, head `e6a9b20cf500d2daf077ee4fa5099e3a8583131b`, jobs `164600968225` (test) and `164600967940` (oss-contract), both success.

Final PR head `b8a84cc5a0e20ea2eaf1f5060a4749498f8995e0`: automatic CI run `53154793932` passed test `164601871366` and oss-contract `164601871609`.

## 2027-01-02 current reassessment

- Current PR #69 head: `99d6b935616aa7bb2a7bdee2ca20314cb6bf5e43` (OPEN). Automatic CI run `53155102787` succeeded.
- F14 regression: RED exit 1 before fix; focused 100-test suite GREEN, exit 0. Read-only Judge: P0/P1 none for this diff; synchronous callback P2 remains.
- Full suite blocked by sandbox loopback socket permission; repository Ruff exit 1 with 215 findings. See `TEST_REPORT.md`.
- Gitleaks source/test/docs scans each exit 0 with no leaks; `uv lock --check` exits 0.
- F14 source/test/evidence repair commit: `5f47f723fc2ba49d2093bbbc0a133a3dba0242dc`; tested SHA is this commit's tree, before the evidence-only SHA-reference update.
- Evidence reference commit / remote PR #69 head: `e5cbc96057082af3297cde5859350e57dcb7ee49`; automatic CI `53158135959` passed test `164612309057` and oss-contract `164612309421`.

## Final Recovery V5 delivery — 2027-01-02

- Evidence commit and PR #69 remote head: `9db9fdc95ebb882b33edee39586228bb74ef7e43` (ordinary fast-forward; PR remains OPEN/unmerged).
- Automatic CI: run `53164213112`, conclusion success; test `164631432074` and oss-contract `164631431756` both success.
- Current local verification and limitations: `TEST_REPORT.md`, `SECURITY_REPORT.md`, `INDEPENDENT_JUDGE_FINAL.md`, and `FINAL_ACCEPTANCE_REPORT.md`.
- `SHA256SUMS` contains 27 entries and passes both `sha256sum -c` and `verify_manifest`; it is an integrity list, not an authenticity anchor.
