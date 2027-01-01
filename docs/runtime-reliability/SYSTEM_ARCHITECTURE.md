# SYSTEM_ARCHITECTURE / RUNTIME_CONTROL_SPEC — Runtime Reliability Platform v1.0

## 役割分担 (C2: Single Runtime Controller 方針)

- **Client** (Hermes / OpenCode / Codex): 推論要求のみ。モデル lifecycle 操作禁止。
- **Router** (llama-swap 系: 4010 shadow / 18081 hermes / 19091 opencode-recovery): リクエスト転送と子プロセス (@basalt) の起動。patched build (WaitReady deadline, circuit breaker, healthTimeout 180s) を正本として継続使用。
- **GPU Lease Manager** (C3, `runtime_reliability.lease`): 全 GPU 操作の単一入口。fail-closed。PID 単独での同一性判定禁止 (PID+start+boot_id)。
- **Recovery Supervisor** (C6, `runtime_reliability.state` + `boot`): 明示状態遷移。BLOCKED は operator gate 経由のみ。
- **Evidence Store**: CHECKPOINT.md / SHA256SUMS / journal 記録 (signals.py)。

統合の現状正直な範囲: 現行 llama-swap 2 系統 (18081/19091) は別バイナリ・別 config で独立稼働中。本プラットフォームは lease/identity/state/loop-guard を **ライブラリ+検証層**として提供し、router への組み込みは別承認ゲート (本 mission では実機 service 変更禁止)。

## モジュール一覧 (`src/optimizer_platform/modules/runtime_reliability/`)

| module | mission | 役割 |
|---|---|---|
| identity.py | C1 | ModelIdentity 複合キー (model sha, adapter sha+composition, quant, engine, context, kv, endpoint, runtime cfg sha)。名前一致で同一性禁止 |
| lease.py | C3 | atomic lease (owner/pid/start/boot/ttl), heartbeat, stale 回収 (holder 生存なら PidReusedError), 破損時 fail-closed |
| protection.py | C4 | in-flight/streaming registry; unload_guard 拒否; drain timeout は異常記録のみ (kill しない) |
| state.py | C6 | 12 状態の許可遷移表; 違反は IllegalTransition |
| loopguard.py | Phase D | CircuitBreaker / RetryBudget / LoopDetector (同一 op の window 内反復で RuntimeError → 自動復旧停止) / idempotent |
| boot.py | Boot Recovery | 順序付き検証 + retry 上限 → BLOCKED; 健全サービス再起動しない |
| reconciliation.py | C5 | drift 検出 (context/client model/router catalog) + propose_fix (backup+SHA256+candidate、traversal guard、元ファイル不変) |
| signals.py | C7 | systemd「Sent signal … on client request」行の構造化記録; requester 不明は UNKNOWN + limitation 明示 |

## 検証順序 (Boot Recovery, 実装済 coordinator)

1. Boot ID 取得 → 2. GPU Driver Health → 3. GPU Lease Integrity → 4. Basalt Health → 5. Router Health → 6. Model Identity → 7. Endpoint Readiness → 8. Client Configuration → 9. API Smoke Test。各 step は retry 上限 (既定 2) を超えたら即 BLOCKED、後続 step は実行しない。