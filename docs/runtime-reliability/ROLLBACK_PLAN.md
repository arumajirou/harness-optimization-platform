# ROLLBACK_PLAN — Runtime Reliability Platform
- 本ブランチは本番 service / 設定 / GPU 状態を一切変更していないため、現時点の本番ロールバックは不要。
- ブランチ取り消し: `git push origin --delete feat/runtime-reliability-20270101` + PR close + `git worktree remove /mnt/e/env/harness/worktrees/runtime-reliability-20270101`。
- apply 後のロールバック: candidate 適用前の backup (SHA256 記録済み、`propose_fix` が生成) を復元。drop-in override (90-runtime-recovery.conf) は 2026-12-31 に導入済みの別資産であり、本ブランチでは変更しない。
- 復元後は health と running だけで実モデル ready と判定しない (readiness = health AND load_confirmed)。
