# RUNBOOK — Runtime Reliability Platform
## 状態確認 (読み取り専用)
- `ss -ltnp | grep -E ':(19091|18081|18083|4010|19214)'`
- `nvidia-smi` (読み取りクエリのみ)
- `systemctl --user status opencode-llama-swap.service`
- `cat /proc/sys/kernel/random/boot_id` (lease 整合用)
## 障害時
- journalctl の `Sent signal` 行を `signals.attribute_signals` に feed → 記録。モデルを停止しない。
- 原因不明なら BLOCKED のまま報告 (state machine: 停止しない)。
- unload 判定: `guarded_unload(registry, lease_held)` — lease 不明なら実行しない (fail-closed)。
## 再起動後 (Boot Recovery)
boot coordinator の順序で検証 (BOOT_RECOVERY_SPEC)。retry 上限超過 → BLOCKED、無制限再試行しない。既存の正常サービスは再起動しない。
## GPU 操作
lease 取得失敗時は一切実行しない (fail-closed)。GPU 実機操作・ベンチは明示承認ゲート。
## 無限ループ防止
LoopDetector (同一 op の window 内反復) / CircuitBreaker / RetryBudget が自動復旧を停止し、原因を evidence に保存する。手動での無限再試行も禁止。
