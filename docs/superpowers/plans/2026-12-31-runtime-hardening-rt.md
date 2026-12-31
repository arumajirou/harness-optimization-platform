# Runtime Hardening RT Implementation Plan（Issue #60 comment 8252658454 準拠）

日付: 2026-12-31 / 基準: main HEAD `226920d1f5`、作業 branch `feat/runtime-hardening-20261231`（基点 `9ce8d8f`、前セッションの T1–T9 未コミット変更を継続使用）
Ancestry 検証: `18b308f`（Issue #60 P0-01..04/P1-01..06 修復）と `533ff38`（v3.2 items A–E）は **当前 HEAD の ancestor**（`git merge-base --is-ancestor` 両方 true）。既存 residency コアはそのまま再利用する（上書き禁止）。

## ギャップ診断（spec v1.0 → 既存）

| RT slice | 既存（再用） | ギャップ（新規/拡張） |
|---|---|---|
| RT01 domain identity/events/state machine | `runtime_state.py`（6状態） | spec §2 の状態機械（STOPPED→LEASE_PENDING→STARTING→LOADING→WARMING→READY、BUSY、DRAINING→STOPPING→VERIFYING_RELEASE、FAILED→QUARANTINED、RECOVERING）へ**進化**（並作機械は禁止）。WorkerIdentity（boot_id/start_ticks/cgroup/cmd fingerprint）、correlation/causation 付き Domain Events |
| RT02 Pydantic contracts | `contracts/`（DTO） | ModelSpec/WorkerIdentity/GpuLease/LifecycleCommand/LifecycleEvent/InferenceRequest/HealthReport の Pydantic v2 定義＋JSON Schema 生成（`contracts/schemas/`）＋contract tests |
| RT03 LeaseStore | `gpu_lease_store.py`+`SqliteLeaseStore`（epoch fencing・in_use 保護・takeover_stale） | spec field 拡張（gpu_uuid, request_id, boot_id, issued_at, heartbeat_at, state）、heartbeat renew、旧レコード移行 |
| RT04 Worker unit adapter | `runtime_workers.py`（SystemdWorkerControl）、`deploy/systemd/` | ownership 検証 port（boot_id+PID+start_ticks+cgroup+cmd fingerprint）、PID 再利用検出 |
| RT05 Supervisor commands | `runtime_supervisor.py`（冪等 ensure/stop/switch） | LifecycleCommand（idempotency_key, expected_generation, actor, reason, deadline, approval_ref）＋command ledger による重複抑止 |
| RT06 Router adapters | `opencode_transport.py`、hermes context guard | Router 状態機械（STARTING/READY/DEGRADED/STOPPING/FAILED）、RouterRegistrationPort、router 再起動→READY endpoint 再登録のみ（reload 禁止） |
| RT07 Health/drain | `health.py`（HealthChecker）、core drain | READY は readiness＋inference probe PASS 必須（HTTP200/PID 不十分）、drain deadline 超過→FAILED/QUARANTINED |
| RT08 Audit/metrics | `runtime_audit.py`（JSONL・redaction） | spec §5 metric 名の実装（Prometheus 本体は新規 stack を作らない: port＋in-memory/file adapter、Grafana は NOT_EXECUTED）、trace correlation |
| RT09 Reconciliation | `recover()`（stale sweep・orphan 回収） | desired/observed 照合、unknown→QUARANTINED（fail-closed）、bounded retry（budget→circuit breaker）、journal 破損 fail-closed＋forensic 保存 |
| RT10 Runbook | RUNBOOK §6 | rollout gates（Wave 0–6）反映、rollback 手順更新 |

## RED テスト20件 → slice 対応

1 router stop≠worker stop → T6既存+RT06 / 2 cgroup に worker 不在 → RT04（fake cgroup fixture） / 3 concurrent acquire 単一 owner → T2既存 / 4 stale token 拒否 → T2/T5既存+RT05（expected_generation） / 5 lease expiry+worker alive→2台目不可 → RT03拡張 / 6 duplicate 冪等 → T4既存+RT05 ledger / 7 disconnect→unload/lease解放なし → RT07 / 8 timeout≠worker death → RT07 / 9 READY requires inference → RT07 / 10 stop VERIFIED requires process+GPU release → RT04/RT09 / 11 PID reuse 拒否 → RT04 / 12 fingerprint mismatch 拒否 → 既存 alias/fingerprint+RT01 ModelSpec / 13 router restart 再登録のみ → RT06 / 14 supervisor restart 重複 spawn なし → RT05/RT09 / 15 unknown→QUARANTINED → RT09 / 16 SIGQUIT router→worker 伝播なし → RT06（fake signal 記録） / 17 worker crash vs router/client 失敗区別 → RT09 / 18 drain deadline bounded・lease  leaked なし → RT07 / 19 retry budget→breaker → 既存+RT09 / 20 journal 破損 fail-closed → RT08/RT09

## DAG

RT01 → RT02 → RT03 → RT04 → RT05 → RT06；RT07 は RT05 依存；RT08 は RT01–RT07；RT09 は RT03–RT08；RT10 は全依存。

## 制約（spec §7/§8 より）

CPU≤8、GPU≤1、writer=1、repair ≤5/batch、同一失敗2回で停止、全タスク timeout、GPU/実service/deploy/commit/push は別承認。状態機械の刷新は既存テストの**拡張**であり緩和ではない（RUN_LOG に記録）。
