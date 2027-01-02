# SYSTEM_ARCHITECTURE — Runtime Reliability Platform v1.1
ミッション: Universal LLM Runtime Reliability & Self-Recovery Platform。
詳細仕様は分割資料を参照: MODEL_IDENTITY_SPEC / RUNTIME_CONTROL_SPEC / GPU_LEASE_SPEC / RECOVERY_STATE_MACHINE / SIGNAL_ATTRIBUTION_SPEC / BOOT_RECOVERY_SPEC / DEPLOYMENT_PLAN / ROLLBACK_PLAN / RUNBOOK / PERFORMANCE_REPORT。
## 構成 (実測トポロジー 2027-01-01)
- Client: Hermes (base_url 19091, context 524288 — drift 検出対象), OpenCode (19091), Loto network_gate 18083→18081。
- Router: 19091 = patched llama-swap-recovery (正本), 18081 = llama-swap (Hermes 名目), 4010 = shadow。
- Runtime: Basalt v0.12.0 serve.server + basalt engine (19214, 192K 通常 identity)。
- 制御層 (本リポジトリ): `src/optimizer_platform/modules/runtime_reliability/` — identity / lease / protection / state+persistence / loopguard / boot / readiness / reconciliation / signals / evidence。
## 設計原則
1. 名前一致でモデル同一性を判定しない (C1 複合キー)。
2. GPU 操作は lease 単一入口、fail-closed (C3)。
3. 推論中モデルの unload 拒否、drain timeout は kill しない (C4)。
4. 状態遷移は明示表のみ、クラッシュ越え永続化 (C6)。
5. 無限ループ防止: retry 上限 / circuit breaker / loop detector / idempotency (Phase D)。
6. 再起動後は順序付き検証、上限超過で BLOCKED、健全サービスを無条件再起動しない (Boot Recovery)。
7. シグナル発行元は記録できたものだけ記録、不明は UNKNOWN (C7)。
8. 本番適用・GPU 操作・サービス再起動は個別承認ゲート。
