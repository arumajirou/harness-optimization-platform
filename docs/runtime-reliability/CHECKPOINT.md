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
## 未実行・ゲート待ち (正直記録)
- GPU 実機テスト/ベンチ (§7 GPU, §8): NOT_RUN — 承認ゲート。
- Router/llama-swap 本体への lease 組み込み、client 設定の自動修復適用、auditd 導入: 承認ゲート対象 (候補のみ)。
- GPU lease 本番移行 (Basalt/loto-harness ロック設計変更): BLOCKED — 公式実装確認 + GPU モデル停止を伴う (保護スタック無停止必須)。Gateway unit 編集/restart: 承認ゲート (候选 diff のみ)。
- 実機 service 再起動: 禁止 (正常稼働中モデル保護 — 調査中 19214 で 192K identity 稼働、VRAM 15.1GB)。
- 独立 Judge: Round 1 完了 (PASS_WITH_FINDINGS)。修復後 Round 2 を別セッションで実施予定 (mission §11/§12)。
