# DEPLOYMENT_PLAN — Runtime Reliability Platform
本ブランチはライブラリ+検証層のみを含む。本番適用 (router 組込・client 設定修正・auditd・GPU テスト) は全て個別承認ゲート:
1. dry-run: import 確認 + 全テスト GREEN (CPU)。
2. 承認後 step A: lease 検証の read-only monitor を cron/systemd timer で常時実行 (変更なし検出のみ)。
3. 承認後 step B: client 設定 drift 是正 — propose_fix の candidate を人手で diff 適用 (backup+SHA256 済み)。
4. 承認後 step C: router/lease 統合 (llama-swap 側) と GPU ベンチ (§8) は別 mission 承認。
本番適用前の必須確認: 現行設定バックアップ+SHA256、現行 Runtime 状態、GPU Lease、Model Identity、Rollback Plan、Recovery Plan、Health Check、変更差分、承認範囲。
本番適用後の必須検証: 元モデル identity 維持 / Router 正常 / Basalt 正常 / Hermes 推論 / OpenCode 推論 / Streaming / GPU Lease / VRAM / 長時間推論 / Recovery 不要の安定。
