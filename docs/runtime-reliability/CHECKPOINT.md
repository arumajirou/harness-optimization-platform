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
## 未実行・ゲート待ち (正直記録)
- GPU 実機テスト/ベンチ (§7 GPU, §8): NOT_RUN — 承認ゲート。
- Router/llama-swap 本体への lease 組み込み、client 設定の自動修復適用、auditd 導入: 承認ゲート対象 (候補のみ)。
- 実機 service 再起動: 禁止 (正常稼働中モデル保護 — 調査中 19214 で 192K identity 稼働、VRAM 15.1GB)。
- 独立 Judge: PR 作成後に別セッションで実施 (mission §11)。
