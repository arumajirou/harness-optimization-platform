# CHECKPOINT — Runtime Reliability Platform (feat/runtime-reliability-20270101)
Base: origin/main `a46bac6d9d2965a5df8f32bc0430c0bdd7463ca1` (隔離 worktree /mnt/e/env/harness/worktrees/runtime-reliability-20270101)。
既存資産再利用: /mnt/e/env/harness/runtime-recovery-20261231 (patched router + 証跡)、loto gpu_handoff (調査対象)、Issues #60/#61 (residency/recovery 関連)。
## v1.0 (53e7e91)
- runtime_reliability 8 modules + 30 CPU tests (RED→GREEN)、ruff/mypy clean、gitleaks 0。
## v1.1 (2027-01-01 追加分、本コミット)
- ギャップ実装 (TDD RED 7件確認 → GREEN 41/41):
  - lease: 前 boot レコード回収 (boot_id キー)、_boot() 統一
  - readiness: health 200 単独を ready としない (Basalt health false positive)
  - persistence: recovery state のクラッシュ越え永続化 + fail-closed
  - protection: guarded_unload (lease 必須、fail-closed)
  - evidence: SHA256SUMS manifest 生成/検証 (tamper/missing 検出)
  - characterization: SIGTERM/SIGQUIT 区別、router_down BLOCKED、API timeout 路径
- docs: 16 成果物へ分割 (SPECS/OPERATIONS 廃止)、RCA に 2027-01-01 実測追記 (logind 再起動、boot 履歴、現行 identity、loto7-nf-model-registry 失敗)。
- 検証: target exit 0 / full pytest exit 0 / ruff pass / mypy pass (12 files)。
## 独立 Judge Round 1 + 修復サイクル1 (2027-01-01)
- Judge (別セッション、読み取り専用): **PASS_WITH_FINDINGS** — Major 1 + Minor 7。HEAD 71d5de0 / base a46bac6 を独立再現検証。
- 修復サイクル1 (TDD RED 5 確認 → GREEN 47/47):
  - **Major-1**: lease 期限切れ回収の判定を呼び出し側 `.alive` フラグ (`_proc_alive`) から **記録済み識別子の /proc プローブ** (`_default_holder_probe`: pid+start_time+boot_id 照合) へ変更。`holder_probe` 注入でテスト可能に。
  - Minor-4: `PersistentRecoveryStateMachine.__init__` で state を ALLOWED 照合、history を MAX_HISTORY=100 で上限。
  - Minor-5: ALLOWED 表の網羅的禁止遷移メタテスト (全 state×target)。
  - Minor-6: `verify_manifest` の path-escape ガード (`..`/絶対/symlink → `escape:` 報告、追跡しない)。
  - Minor-7: RUN_LOG の SHA256SUMS entry 数を訂正 (17→実測 15)。
  - Minor-8: heartbeat の現行 owner/pid 再検証 (所有者変化で拒否)、drain `waited_s` の契約を docstring に明記。
- 検証 (修復後): target 47/47 exit 0 / full pytest exit 0 / ruff pass / mypy pass (12 files) / gitleaks 0×3 (exit 0)。
## Phase 2/3 — Single GPU Lease Authority + Gateway 解析 (2027-01-01、本コミット)
- **GPULeaseAuthority** (lease.py): flock=排他の真実源 + JSON レコード=識別メタデータ。generation (boot 内継続/跨ぎ 1 再開)、矛盾時 fail-closed (PidReusedError)、owner 束縛 heartbeat/release、recovery race 単一 winner、読み取り専用 audit() (レコード vs /proc/locks)。authority テスト 11 件 RED→GREEN、計 58/58。
- audit 実装修正: 0 バイト file (生 flock) を corrupt-record と誤判定 → 空=レコードなし に修正 + 回帰テスト。
- 証跡文書: GPU_LEASE_AUDIT.md (実測 lock テーブル: gpu_0.lock=stale-record-live-holder、delegated-slot=record-without-holder、dedicated gpu.lock=holder-without-record)、GPU_LEASE_MIGRATION.md (単一 authority 設計、本番移行 BLOCKED 根拠)、GATEWAY_RECOVERY.md (ProtectSystem=strict×uv cache 読み取り专用 → os error 30 ×5 → burst cap。修復候选 B 推奨、未適用=承認ゲート)。
- 検証: full pytest exit 0 / ruff pass / mypy pass (12 files) / gitleaks 0+0。保護スタック (Basalt 3094837:19214、GPU ~97%) 無干渉を確認。
## Judge Round 2 + 修復サイクル2 (2027-01-01、8fa9e36)
- Judge Round 2 (別セッション読み取り専用、HEAD 7dffa3c): **PASS_WITH_FINDINGS — P0/P1 ゼロ**。Round 1 Major-1 真修復確認済み。残: Minor 5 (未修復再指摘 Minor-3 + 新規 N1-N4)。rr-judge-output3.txt。
- 修復サイクル2 (TDD RED 3 確認 → GREEN 61/61):
  - **N2**: `_default_holder_probe` の /proc stat field-22 パースを純関数 `_parse_starttime` に抽出 + 直接テスト 2 件 (合成データ + 実 self pid の pid-reuse 形状)。
  - **N3**: `GPULeaseAuthority.release` の unlink → **truncate** (保持中ハンドル経由、inode 保持) — flock-on-unlinked-file 競合窓を閉じる + テスト 1 件 (inode 一致 + audit free + 再取得)。
  - **Minor-3 (再指摘)**: RECOVERY_STATE_MACHINE.md の「retry budget で制限」誇張を訂正 — RetryBudget は独立 loopguard、state machine 未配線を明記。
  - **N1**: TEST_REPORT.md 47→61 tests + coverage map (authority 11 + cycle-2 3) 更新。
  - **N4**: GATEWAY_RECOVERY.md port 記述訂正 (提案 config は 2026-08 作成・現行は既に 18471、パス記載)。GPU_LEASE_MIGRATION.md release 表現も truncate に同期。
## Judge Round 3 + Final Acceptance (2027-01-01、最終コミット)
- Judge Round 3 (別セッション読み取り専用、HEAD 8fa9e36、rr-judge-output4.txt): **PASS_WITH_FINDINGS — P0/P1 ゼロ・Final Acceptance 進行可**。R2 所見 5 件すべて「確認済み」。新規 3 件 (repo 全体 ruff 215 既存 / check_docs missing 5 件・従来記録 6 は誤記 / tests gitleaks 3 件既存合成 fixture) は記述注記で対応。サイクル上限 3・使用 2。
- 注: R3 初回起動は 590s ハーネスタイムアウトで中断 → 探索限定プロンプトで再起動完走 (RUN_LOG #20)。
- 最終文書: INDEPENDENT_JUDGE_FINAL.md / FINAL_ACCEPTANCE_REPORT.md (PARTIALLY_VERIFIED) / TASK_DAG.json (13/18=0.722) / FINDINGS_REGISTER.csv (12 件) / EVIDENCE_INDEX.md / GPU_BENCH_PLAN.md / LOAD_UNLOAD_LOOP_REPORT.md (19214 churn 観察・不介入)。
- CPU-only microbench: lease acquire+release p50=0.601ms/p95=0.742ms、contingency 排他成立。
## 未実行・ゲート待ち (正直記録)
- GPU 実機テスト/ベンチ (§7 GPU, §8): NOT_RUN — 承認ゲート。
- Router/llama-swap 本体への lease 組み込み、client 設定の自動修復適用、auditd 導入: 承認ゲート対象 (候補のみ)。
- GPU lease 本番移行 (Basalt/loto-harness ロック設計変更): BLOCKED — 公式実装確認 + GPU モデル停止を伴う (保護スタック無停止必須)。Gateway unit 編集/restart: 承認ゲート (候选 diff のみ)。
- 実機 service 再起動: 禁止 (正常稼働中モデル保護 — 調査中 19214 で 192K identity 稼働、VRAM 15.1GB)。
- 独立 Judge: Round 1 PASS_WITH_FINDINGS (Major 1 + Minor 7) → サイクル1 (8d6b4a7)。Round 2 PASS_WITH_FINDINGS (P0/P1 ゼロ、Minor 5) → サイクル2 (8fa9e36)。Round 3 PASS_WITH_FINDINGS (P0/P1 ゼロ・進行可) — 完了。

## Universal LLM Runtime Final Recovery v3.1 (2027-01-01)
- 対象: `7c6c01c6a22299905e3e5dff7fa27392dd883ad6` (親 `b02bec0453506f345a56908eaf2fe2dd3f9dda42`)。PR #69 は OPEN、remote head は `b02bec0`。このrun時点の判定は **PARTIALLY_VERIFIED**。
- 親からの37ファイル (27 source + 10 tests) を再利用。Ruff所見19件を修正し、追加ファイルRuff pass、27 source files mypy pass。
- CPU全テスト: 親 `b02bec0` = 1243 passed / 5 skipped / 3 warnings / 88.93s / exit 0。対象 `7c6c01c` 初回 = 1368 / 5 / 3 / 90.12s / exit 0、lint修正後 = 1368 / 5 / 3 / 102.20s / exit 0。対象は125件増、実行時間は測定2回で変動があるため製品runtimeの性能改善とは解釈しない。
- Security: gitleaks source全体と追加10 test filesは0 findings。tests全体scanは既存の合成fixture 2箇所とpytest生成pycに3 findings (generic-api-key) を返した。実値はredactされ、追加37ファイルには該当なし。
- WaitReady/RCA再検証: 旧 `doSwap` WaitReady長時間滞留とロード中health 200は別症状。readinessのhealth AND load-confirmed則はpure gateで、実router応答を読むadapterは未接続。llama-swap #949 はEnsureReadyをprocess run-loop内で直列化するstart/stop race修正で、上記2症状を単独では解決しない。
- Integration: lease monitorは観測値の純評価でOS/GPUから採取しない。Readiness/Thinking/Independent Control Plane/lease monitorはbootstrap/interfacesの要求経路に未配線。switch authorizationは期限・一回消費がなく、Issue #60要件未達。OpenCodeではprocess 2件を観測したが、session一覧で対象Build/Planを特定できず、sessionを変更していない。
- Hermes: `desktop-state --no-network` でmain 1 + named profiles 16、resolvable 17/17。静的解決のみでlive inference/livenessは未検証。
- GPU安全ゲート: nvidia-smi読取でBasalt PID 3243928 が15138 MiB、GPU全体15186/16303 MiB使用。T-G2〜T-G10は **NOT_RUN**。モデル/adapter/driver/serviceの変更なし。
- 新Independent Judge: **PARTIALLY_VERIFIED**、P1 findings 5。対象はreadiness実接続、llama-swap adapter欠如、lease monitor/Basalt統合欠如、one-time authorization欠如、control-plane/thinking production wiring欠如。GPUと本番切替は未実施。


## PR #69 acceptance continuation — 2027-01-01

### Session reassessment — 2027-01-02
- Revalidated repository/PR identity: local and remote PR #69 head `99d6b935616aa7bb2a7bdee2ca20314cb6bf5e43`; branch `design/remediation-20270101`; clean before this session. GitHub reports PR OPEN, 33 inline threads, Issues #60/#61/#62 open, and automatic CI `53155102787` success on that SHA.
- Repaired finding F14: caller-provided `required_order` can no longer redefine the mandatory nine-step boot sequence. TDD shortcut regression: RED on previous implementation (one-step sequence accepted, exit 1); GREEN after fix. Runtime reliability suite passes (100 tests, exit 0); scoped Ruff and mypy pass.
- Independent read-only Judge: P0=0, P1=0 for this diff; P2 synchronous callback can still hang because callbacks remain synchronous and uninterruptible.
- Full suite could not complete in the sandbox. First failure: loopback contract test denied socket creation (`PermissionError: Operation not permitted`); a later full run was interrupted after additional failures/errors. Repository-wide Ruff remains 215 findings. No GPU/production action performed.
- Current 42-task ledger: 36 VERIFIED / 4 PARTIALLY_VERIFIED / 2 BLOCKED. F18 external evidence trust anchor and F23 safe synchronous callback interruption remain unresolved. No remote push or independent full-mission Judge result for this session.
- Source/test/evidence repair commit: `5f47f723fc2ba49d2093bbbc0a133a3dba0242dc`; evidence reference commit: `e5cbc96057082af3297cde5859350e57dcb7ee49`.
- Normal fast-forward push completed to `feat/runtime-reliability-20270101`; PR #69 readback matches `e5cbc96057082af3297cde5859350e57dcb7ee49`. Automatic CI run `53158135959` passed `test` job `164612309057` and `oss-contract` job `164612309421`.

Base/local branch: `design/remediation-20270101` at `ca502f3f7ce06d6d8b05b06b963732fe9d748bee`; remote feature branch initially matched. Source/test changes are staged for final review; do not rename/switch the local branch. Repair cycles used: 2 of maximum 3.

TDD evidence:
- Added regressions before repairs for lease authority ownership, same-ID request tracking, persistence failure/concurrent writers, path/symlink safety, evidence truncation/path escape, idempotency bounds/concurrency, boot retry/order, identity/endpoint reconciliation, auth replay/expiry, signal parse failures, unload/release race, and forged heartbeat token.
- Confirmed RED for the unload/release race and forged heartbeat token. Both now pass. Latest focused runtime + thinking-control suite before the final heartbeat patch was 111 passed; runtime-only after heartbeat patch was 99 passed.
- Latest full CPU suite after all code changes: 1409 passed, 5 skipped, 3 existing unknown-marker warnings; 109.29 s, exit 0.
- Changed-scope Ruff and mypy pass. Repository-wide Ruff reports 215 existing findings; repository-wide mypy reports 112 errors across 19 files. `pip-audit` is unavailable.
- Gitleaks found no secrets in changed source, evidence docs, or changed tests. GPU status: NOT_RUN.

Independent Judge previously found P0/P1 none after the unload mutex fix, then independently exposed heartbeat token mismatch (P2); a regression was RED then GREEN. Final Judge reread after this exact fix is pending and must be recorded before delivery.

Residual design limits: caller-supplied boot order can override the canonical default; a valid partial manifest deletion or joint evidence+manifest rewrite needs an external immutable/signed trust anchor; arbitrary synchronous boot callbacks cannot be safely cancelled. Production call paths and auth adapters remain unconnected. No production config or service was modified.

Final Judge recheck completed: P0/P1 none; P2 boot-order override, evidence anchor, and production wiring remain. Focused runtime + thinking-control suite: 112 passed, exit 0.

Repair commit: `d0d782a85621469c101f70ad48a662229a2a50e1`. The required local branch name is preserved. 

## Runtime recovery V5 reassessment — 2027-01-02

- Pinned start/local/remote PR #69 head: `1b046143947383ec05194da12f5b9f1137f9a6ab`; checkout was clean before this session. The fixed branch is `feat/runtime-reliability-20270101`.
- Re-read project policy, README, implementation instructions, dependency files, all requested runtime reports, and the 42-task ledger. Re-read PR #69 through the connected GitHub source: 33 threads = 8 unresolved/current (3 High, 5 Medium), 23 unresolved/outdated, 2 resolved. No remote thread state was changed.
- F01: existing flock authority was revalidated with a new actual two-process barrier race; one worker acquired and one received `LeaseHeldError`.
- F15/F16/F17/F21/F25/F26/F29: added/rechecked approval authentication and concurrent single-use tests, full client/router identity comparison with missing-evidence findings, endpoint missing/drift reporting, signal timestamp/parse visibility, idempotency concurrency, and lease-expiry assertions.
- F18: implemented canonical signed JSON manifests with detached Ed25519 signatures, externally supplied key IDs/public keys/revocations, external inventory and minimum-sequence inputs. Test keys are ephemeral. Legacy `SHA256SUMS` remains explicitly unsigned integrity-only. Production trust-store, signer and durable anti-rollback/inventory provisioning are not present.
- F23: checks and retries run in a disposable spawned worker with bounded parent wait, cancellation, crash classification, termination/kill, and cleanup. Required cases are covered. Five 0.15 s timeout runs on the tested implementation commit measured 0.1524–0.1576 s (maximum 0.1576 s). Arbitrary universal interruption cannot be guaranteed for uninterruptible kernel tasks or process-group escape; F23 remains BLOCKED under the stated acceptance rule.
- No GPU, model, router, service or production configuration was touched. Git remote read: anonymous HTTPS succeeded at the fixed SHA. SSH is blocked by `/etc/ssh/ssh_config.d/20-systemd-ssh-proxy.conf` mode 777; existing `gh` token is invalid. No credential configuration was changed.
- Source/test verification and independent Judge evidence are complete. Final remote delivery and evidence hashes remain pending.
- Implementation commit / tested SHA: `8d3505340729d5ed4b30ffcfb96c5c6dd1600bc9`.
- Post-commit focused suite: 145 passed, exit 0, 5.11 s. Post-commit full repository pytest: 1434 passed, 5 skipped, 3 warnings, exit 0, 96.43 s (bounded 180 s fail-fast command). An earlier attempt emitted failure/error markers and was interrupted (exit 130, no summary); bounded fail-fast rerun passed.
- Independent Judge recheck: PARTIALLY_VERIFIED, P0=0/P1=0; F23 remains BLOCKED for universal hard interruption. No review thread changes.
- Rollback Judge recheck: preserve-first plan passes; remote branch deletion and worktree removal require explicit approval plus verified backup.
- Evidence manifest: regenerated with 27 unique entries including EVIDENCE_AUTHENTICATION.md; `sha256sum -c` all OK and `verify_manifest` returns `[]`. FINDINGS_REGISTER has 49 records, 36 unique F IDs, two retained F01 review rows, and all rows parse within the declared CSV width.
- Remote write preflight: HTTPS `git push --dry-run` succeeds for current HEAD `8d3505340729d5ed4b30ffcfb96c5c6dd1600bc9` against remote `1b046143947383ec05194da12f5b9f1137f9a6ab`; no remote update occurred. Actual push still pending.
- At this checkpoint, implementation is committed locally. Evidence docs remain uncommitted; push, GitHub branch readback, automatic CI, final evidence hashes and P06 remain pending.

PR #69 automatic CI run `53154182366` passed on `fe2e6b07475e10c96c129da581dbab0102d29e04` (test `164599956743`, oss-contract `164599956466`).

Delivery verified: local branch remains design/remediation-20270101; final PR #69 head is b8a84cc5a0e20ea2eaf1f5060a4749498f8995e0; automatic CI run 53154793932 passed both jobs.

## Final remote delivery — 2027-01-02
- Evidence commit `9db9fdc95ebb882b33edee39586228bb74ef7e43` was pushed by ordinary fast-forward (exit 0). `git ls-remote` and PR #69 metadata both returned this SHA; PR remains OPEN and unmerged.
- Automatic CI run `53164213112` concluded success: test job `164631432074`, oss-contract job `164631431756`.
- Evidence manifest was regenerated after documentation updates; all 27 entries pass `sha256sum -c`, and `verify_manifest` returns `[]`. Manifest file SHA256 is recorded in the final response because including it in the manifest would be circular.
- Overall remains PARTIALLY_VERIFIED: F23 universal hard interruption and production trust provisioning remain blocked; GPU/production work is NOT_RUN.
