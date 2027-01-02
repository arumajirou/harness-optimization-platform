# RUNTIME_CONTROL_SPEC (C2) — Single Runtime Controller 方針
## 役割分担
- **Client** (Hermes / OpenCode / Codex): 推論要求のみ。モデル lifecycle 操作禁止。
- **Router** (llama-swap 系: 4010 shadow / 18081 hermes / 19091 opencode-recovery): リクエスト転送と子プロセス (@basalt) の起動。patched build (WaitReady deadline, circuit breaker, healthTimeout 180s) を正本として継続使用。
- **Runtime Controller** (本プラットフォーム): モデル lifecycle の単一制御入口として lease/identity/state/loop-guard を提供。
- **GPU Lease Manager** (C3): 全 GPU 操作の単一入口。fail-closed。PID 単独での同一性判定禁止 (PID+start+boot_id)。
- **Recovery Supervisor** (C6): 明示状態遷移。BLOCKED は operator gate 経由のみ。
- **Evidence Store**: CHECKPOINT.md / SHA256SUMS / journal 記録 (signals.py) / evidence.py manifest。
## Readiness (health false positive 排斥)
`readiness.verify_ready(health_ok, load_confirmed)` — health 200 単独では ready にしない (Basalt はロード中にも 200 を返すことが 2026-12-31 に確認済み)。readiness = endpoint health AND load 完了確認。
## 統合の現状正直な範囲
現行 llama-swap 2 系統 (18081/19091) は別バイナリ・別 config で独立稼働中。本プラットフォームは lease/identity/state/loop-guard を **ライブラリ+検証層**として提供し、router への組み込みは別承認ゲート (本 mission では実機 service 変更禁止)。既存 API (llama-swap /v1, basalt serve.server) の互換性維持を前提に、client 側の変更を仮定しない。
## モジュール一覧 (`src/optimizer_platform/modules/runtime_reliability/`)
| module | mission | 役割 |
|---|---|---|
| identity.py | C1 | ModelIdentity 複合キー。名前一致で同一性禁止 |
| lease.py | C3 | atomic lease (owner/pid/start/boot/ttl), heartbeat, stale 回収 (holder 生存なら PidReusedError), 前 boot レコード回収, 破損時 fail-closed |
| protection.py | C4 | in-flight/streaming registry; unload_guard 拒否; guarded_unload (lease 必須); drain timeout は異常記録のみ (kill しない) |
| state.py / persistence.py | C6 | 12 状態の許可遷移表; 違反は IllegalTransition; クラッシュ越え永続化 |
| loopguard.py | Phase D | CircuitBreaker / RetryBudget / LoopDetector / idempotent |
| boot.py | Boot Recovery | 順序付き検証 + retry 上限 → BLOCKED; 健全サービス再起動しない |
| readiness.py | C4/C6 | health 200 単独を ready としない |
| reconciliation.py | C5 | drift 検出 + propose_fix (backup+SHA256+candidate、traversal guard、元ファイル不変) |
| signals.py | C7 | systemd「Sent signal … on client request」行の構造化記録; requester 不明は UNKNOWN |
| evidence.py | 監査 | SHA256SUMS manifest 生成と検証 (tamper/missing 検出) |
