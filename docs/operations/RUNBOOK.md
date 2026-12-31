# Operations Runbook（運用 runbook）

P13「監視・アラート・停止手順・復旧・照合の runbook 試行」の運用手順。
本 runbook は **local/loopback 検証済み**の手順のみを記載し、実障害対応・live 運用は
live 承認後に再記録する（未確定項目は「未定」と明記）。

- 手順の出典: [VALIDATION.md](../implementation/VALIDATION.md) §CLI lifecycle・§ローカルLLMサーバーの起動失敗からの復旧
- 受入定義: [FINAL_ACCEPTANCE.md](../implementation/FINAL_ACCEPTANCE.md) P13
- 試行記録（var/ は Git 管理外）: `var/runs/full-completion-20261227/runbook-trial.log`
- 制約（Global Constraints）: 既存 process の停止・再起動禁止。Docker/GPU/live training/
  モデル download/有料 API は個別承認ゲート。秘密情報を証跡・設定ファイルに書かない。

## 1. 監視 — 何を見るか

すべて実在する CLI/store 接口のみ。自動監視基盤はこのリポジトリに**存在しない**（手動チェックリスト、§2）。

| 見ること | 接口 | 主な字段 |
|---|---|---|
| trial 状態 | `experiment status --id <id>` | `trials[].status`（終端: SUCCEEDED/FAILED/TIMED_OUT/CANCELLED）、dispatch 状態（PENDING/DISPATCHING/DISPATCHED/COMPLETED/UNCERTAIN/START_FAILED）、`idempotency_key` |
| budget | 同上 `budget` | `settled_total` / `open_total` / `open_reservations` / `settled_reservations` / `unknown_reservations`、experiment の `budget_limit` |
| deployment | `deployment status` | active/previous/generation・history |
| モデルサーバー | `model-server ensure --config <json>` | `state`（例: already_running）/`attempts`/`pid`。PID は `<log_path>.pid`、log_path は設定字段 |
| watchdog | `model-server watch --config <json> [--once] [--interval s]` | 異常終了のみ再起動（`max_restarts` 予算）、意図的停止は再起動しない |
| telemetry イベント | `Event`（kind: trial_started/trial_finished/promotion/rollback/telemetry）と `TelemetryResult` | `status`: DELIVERED/FAILED/NOT_RUN。telemetry は観察のみで実験トランザクションを変えない。Opik sink は任意（redaction 境界あり） |
| ledger 進捗 | `acceptance status` | エントリとカテゴリ別 progress |

## 2. アラート条件（手動チェックリスト）

自動アラート機構は存在しない（未実装 — 実装は live 運用後、未定）。演算者は以下を定期確認する:

1. `experiment run` の終了コード 1 / gate `INCONCLUSIVE`（例: `execution_not_started`）。
2. trial の `UNCERTAIN`、`EXECUTION_UNCERTAIN` 保留、`open_reservations`/`unknown_reservations` の残留。
3. `settled_total` が `budget_limit` に接近（超過 settlement の疑い）。
4. watchdog の再起動予算尽き（gave_up）/ `max_restarts` 到達。
5. telemetry の `FAILED` 状態。
6. エスカレーション経路: **未定**（§5）。

## 3. 停止手順

- **所有プロセスのみ停止する**: 自分が起動したサーバーの PID は `<log_path>.pid` に記録される。
  `kill "$(cat <log_path>.pid)"` でその PIDのみ停止（試行で実測、§6）。
- 監視対象サービスの意図的停止: `model-server watch-stop --config <json> --name <name>`
  （記録され、以後 再起動しない）。解除は `model-server watch-resume`（意図的停止マーカーと
  再起動予算をクリア）。
- **既存 process には一切触れない**（停止・干渉禁止）。実モデルサーバーの停止手順: **未定**（live 承認後）。
- Docker 等の実隔離・GPU・live training は個別承認ゲート対象で、runbook の範囲外。

## 4. 復旧手順

1. **起動失敗からの復旧**: 起動コマンドが受理・課金されないまま失敗した場合（`START_FAILED`/
   `execution_not_started`）は予約が解放され、**同じ冪等キーで `experiment run` を再実行**できる。
   試行実測: run-1 exit 1（execution_not_started）→ 再実行 run-2 exit 0（PASS、promoted）。
   実サーバーは `configs/profiles/local_model_server.example.json` を複製して設定する。
2. **送信後切断・timeout**: `EXECUTION_UNCERTAIN` で保留される。盲目の再実行は禁止 — まず §4.5 の照合。
3. **rollback**: `deployment rollback`（previous healthy へ復元）。rollback 済み候補を既存 PASS
   報告だけで再昇格しない（CAS generation が stale を拒否）。
4. **resume**: `experiment run --id <id>` は保存済み execution から再開する（重複試行・重複課金なし）。
5. **open reservation の手動照合**: `experiment status --id <id>` の
   `budget.open_reservations` / `unknown_reservations` を確認し、各予約の settlement 状態
   （`billing_state`: REPORTED/UNKNOWN/UNCERTAIN/SETTLED）を照合してから再実行する。
   照合ロジックの実体: `src/optimizer_platform/modules/experiments/reconciliation.py`。
   unknown cost は zero cost にせず、`--cost-unknown` 作成の experiment は `INCONCLUSIVE`/exit 1 が設計動作。
6. **復旧時間の計測**: 試行では停止→復旧サイクル 0.477s（中間 status 確認含む。§6 実測値）。
   実障害での復旧時間計測: **未定**（live 運用後、P09 と同時）。

## 5. 担当・エスカレーション

- 担当（owner）: **未定**
- エスカレーション経路: **未定**
- オンコール体制: **未定**

（live 運用開始時に確定し、本 runbook と ledger P13 note を更新すること。）

## 6. 試行記録（2026-12-28、Task 13）

- 手順: [VALIDATION.md](../implementation/VALIDATION.md) §ローカルLLMサーバーの起動失敗からの復旧 の
  flaky_server 例（`examples/local_model_server/flaky_server.py` — モデルを読み込まない代役、
  `--fail-times 3`、`max_start_attempts: 2`）。
- 制約遵守: loopback（127.0.0.1:18999、実行時に `ss -tln` で空きを再確認）・fake backend・
  所有プロセスのみ停止（kill 対象は自分が起動した代役の PID のみ）。既存 process への干渉なし
  （試行前後の process snapshot と kill 対象 PID の死亡確認をログに記録）。
- 証拠: `var/runs/full-completion-20261227/runbook-trial.log`（var/ は Git 管理外）。
- 実測（exit code・elapsed）:

| コマンド | exit | elapsed | 備考 |
|---|---|---|---|
| `experiment create --id e1` | 0 | 0.124s | |
| `experiment run`（1回目、起動失敗） | 1 | 0.393s | gate INCONCLUSIVE / execution_not_started、trial_count 0 |
| `experiment status`（失敗後） | 0 | 0.076s | trials=[]（保留）、open_reservations=[]（予約解放） |
| `experiment run`（2回目、復旧） | 0 | 0.401s | gate PASS / promoted、trial SUCCEEDED、settled 500000 |
| `experiment status`（復旧後） | 0 | 0.083s | trial 1件・open 0・unknown 0 |
| `model-server ensure` | 0 | 0.080s | already_running |
| 停止（自分の PID のみ kill） | 0 | 0.002s | kill 後 pid 死亡を照合 |

- 停止→復旧サイクル（run-1 失敗終了 → run-2 成功終了、中間 status 含む）: **0.477s**。
- 限界: fake/loopback 試行のみ。実障害対応・実モデルでの復旧時間・live アラートは **未定**（live 承認後）。

## 6. ランタイム強化（2026-12-31、runtime hardening）

設計: [specs/2026-12-31-runtime-hardening-design.md](../superpowers/specs/2026-12-31-runtime-hardening-design.md) / 監査: [audit](../superpowers/specs/2026-12-31-runtime-hardening-audit.md) / ADR: [RH-003](../adr/2026-12-31-RH-003-systemd-ownership.md)

### 6.1 生命周期操作（唯一の入口）

モデル worker の start/stop/switch は **Runtime Supervisor CLI のみ**:

```bash
PYTHONPATH=src uv run python -m optimizer_platform.interfaces.cli.main runtime status  --config <runtime.json>
... runtime ensure --model <m> --config <runtime.json>
... runtime stop   --model <m> --config <runtime.json>
... runtime switch --to <m> [--request-id R] --config <runtime.json>   # one-time 承認必須
... runtime recover --config <runtime.json>
... runtime audit --tail 20 --config <runtime.json>
```

`systemctl start/stop model-worker@*` の直呼びは禁止（router 含む）。router unit は worker への依存辺を持たないため、router 再起動は worker を終了させない（構造保証は `tests/unit/tools/test_systemd_units.py`）。

### 6.2 復旧手順（supervisor / worker クラッシュ後）

1. `runtime recover` を実行: 期限切れ lease を回収（in-use は保持）、state の resident worker が活性でなければ孤児として回收し phase=ABSENT へ正規化。
2. `runtime status` で phase/resident/last_error を確認。
3. 必要なら `runtime ensure --model <m>`（冪等）。再起動回数は `restart_counts`、上限超過で gave_up（`last_error` に記録）。
4. 監査確認: `runtime audit --tail 50`（`*_denied` イベントと `write_failures` を見る）。

### 6.3 ロールバック手順

- switch 失敗: one-time 承認は消費される（再試行には再承認）。旧 worker は drain 後に停止済み → `runtime ensure --model <旧>` で復帰（state は ABSENT からやり直し）。
- state 破損: `state_file`（既定 `state_dir/state.json`）は原子置換のため半端な書き込みが起きない。整合性が疑わしい場合のみバックアップから復元（`var/` は git 対象外、復元は承認後）。
- 実験候補のロールバックは既存 `deployment rollback`（本节対象外）。

### 6.4 禁止事項（再掲）

無関係 GPU プロセスの kill、既存 Basalt process / router service の再起動、driver・モデルファイル・DB内容の変更、承認なしの GPU テスト・deploy・workflow 実行。

## 7. RT wave 追加手順（Issue #60 spec v1.0 / 2026-12-31 第2セッション）

設計: [RT plan](../superpowers/plans/2026-12-31-runtime-hardening-rt.md) / spec: Issue #60 comment `8252658454`

### 7.1 QUARANTINE 対応（unknown ownership / 矛盾状態）

`runtime recover --proc-table` 系検査で ownership 不明（proc observation None）の場合、phase は **QUARANTINED** になる（FREE にはしない・fail-closed）。QUARANTINED 中の `ensure` は拒否される。手順:

1. `runtime status` で phase=quarantined と last_error を確認。
2. 実 process table（boot-id/PID/start-ticks/cgroup）を調査し、所有権を確定する（PID 単独一致は再任用の疑い → 拒否される）。
3. 観測可能になったら再度 `runtime recover`（QUARANTINED → RECOVERING → STOPPED のみ許可、READY への直行は不可）。
4. `runtime ensure` で再開。restart_counts は界隈予算（max_restarts）を参照。

### 7.2 監査ジャーナル破損対応

`state_dir/audit-journal.jsonl` は append-only。読み込み時に破損行（JSON 不正・event_id/kind 欠落）がある場合、読み込みは **fail-closed**（JournalCorruption、行番号付き）。ファイルは上書き・削除せずフォレンジック証拠として保存し、別名で退避してから再作成する。書込失敗は lifecycle を塞がない（write_failures カウント）。

### 7.3 メトリクス（spec §5、Prometheus 本体は新規 stack を作らない）

`RuntimeMetrics`（in-memory registry、spec 13 メトリクス名のみ許可）:
`llm_worker_state` / `llm_worker_restart_total` / `llm_router_restart_total` / `llm_gpu_lease_owner` / `llm_gpu_lease_conflict_total` / `llm_gpu_lease_stale_total` / `llm_model_load_duration_seconds` / `llm_model_ready_total` / `llm_inflight_requests` / `llm_request_cancel_total` / `llm_request_timeout_total` / `llm_worker_gpu_memory_bytes` / `llm_reconciliation_mismatch_total`。
Prometheus/Grafana への export adapter は別承認（実 monitoring stack 導入は Wave 5 後）。

### 7.4 Rollout gates（spec §6 Wave 0–6）

- Wave 0–4（読み取り監査・domain/contract・isolated prototype・test harness・shadow reconciliation）: **CPU 範囲で完了済み**（本 worktree のテスト・証跡参照）。
- Wave 5（deployment plan: unit file/config diff・rollback・preflight・オペレータ承認）: **NOT_EXECUTED**（別承認）。
- Wave 6（target-host validation: 保守ウィンドウ・1モデル・1GPU writer・固定SHA証拠・独立Judge）: **NOT_EXECUTED**（別承認）。GPU 実行は明示承認必須。

## 8. Blocking defect repair（2026-12-31 第3セッション、J-01/J-03/J-02/J-05/J-06）

Independent Judge（`var/runs/runtime-hardening-20261231/judge/REPORT.md`）の blocking 指摘修复。証跡: `var/runs/runtime-hardening-20261231/repair/`。

### 8.1 STOP 検証失敗対応（J-03）

`runtime stop` が phase≠stopped（例: failed）で終了した場合、**STOPPED を報告しない**。worker プロセスが生存するままの stop は GPU lease を解放せず FAILED に入る（last_error に検証証拠: unit_inactive/pid_identity/start_time/boot_id/cgroup/descendants/endpoint/GPU 照合）。手順:

1. `runtime status` の last_error で失敗検査を確認。
2. 生存プロセスの所有権を特定して停止（**無関係プロセスの反复 kill 禁止** — stop 要求は lifecycle 呼び出し1回分のみ）。
3. `runtime recover` で验证后再 ensure。QUARANTINED 経路は §7.1。

### 8.2 Lease 競合 / unique index 違反（J-01）

acquire は `BEGIN IMMEDIATE` 単一トランザクション（sweep→排他チェック→epoch→insert）で直列化され、DB レベルで単一 active lease を強制する（constant-expression unique index）。並行 acquire は exactly-one winner（他は LeaseDenied/LeaseWaitTimeout、SQLITE_BUSY は deadline 付き有限リトライ）。store -open が `LeaseStoreError`（duplicate active leases）の場合、legacy DB にアクティブ lease が2件以上残存した状態 — 上書き・自動削除せず、オペレータが所有権を確定して解消するまで fail-closed。

### 8.3 Recovery identity（J-02）

recover は observed worker を adopt する前に記録済み WorkerIdentity（`record_worker_identity`）と照合する。invalid PID / invalid start time / boot_id・cgroup・fingerprint 不一致 / stale lease generation / 未記録 identity はすべて **QUARANTINED**（READY 直行不可）。PID 単独一致は再任用として拒否。

### 8.4 Circuit breaker と再起動台帳（J-05）

ensure 失敗・quarantine・record_restart は既存 `CircuitBreaker`（ResidencyController 所有）に failure を計上し、READY 到達で success として閉じる。`backoff` は budget 枯渇（gave_up）に加え **circuit open 中は抑制**（cooldown 後の half-open で1回のみ許可）。同一 quarantined unit への反復 recover は breaker を二重消費しない。無限再起動ループは max_restarts + breaker の二重上限で遮断。

### 8.5 Model registry / alias（J-06）

`ModelEntry` は effective configuration（base model・quantization・context・KV・adapter hash/scale・speculative decoding・engine args）を持ち、`effective_fingerprint()`（SHA256）で同一性を判定する。`register_alias(alias, canonical)` は fingerprint 相違时 **RegistryError**（CLI config load は rc=2）。supervisor の ensure/dispatch は alias を canonical へ解決し、controller の fail-closed alias 経路へ fingerprint を同期する。legacy config（新フィールド欠落）は defaults で後方互換（非破壊マイグレーション）。

## 9. J-04 監査 fail-open ポリシー（2026-12-31 第4セッション）

### 9.1 明示ポリシー（ADR-RH-005 追記）

- **認可は監査を参照しない**: lifecycle 認可経路（TransitionController.consume、状態遷移表、registry 検証、generation fencing）は auditor/journal を参照しない（grep 証拠、judge REPORT J-04）。したがって監査書込失敗は unauthorized operation を可能にしない。
- **制御フローは fail-open を維持**: 監査書込失敗（OSError）は lifecycle 操作を中断しない。既存テスト `test_write_failure_counted_not_raised` が不変条件を固定。
- **証拠欠如は黙認しない（escalation 必須）**: 重要 lifecycle kind（`CRITICAL_LIFECYCLE_KINDS`: stop_model / switch_model / recover / ModelStopRequested / ModelStartRequested / RecoveryBlocked、および `*_denied` セキュリティイベント）の書込失敗は、境界付き（maxlen=128、total カ운タは無制限）のインメモリ escalation（`gaps_snapshot()`）として記録し、CLI の lifecycle 出力（`audit_gaps` キー）と `runtime audit` コマンド（`critical_gaps` キー）で必ず表面化する。

### 9.2 監視要件（運用）

- `runtime audit` コマンドの `write_failures` / `critical_gaps_total` を定期チェック対象とする（§1 監視清单への追加）。
- `critical_gaps_total > 0` は **即エスカレーション対象**: 該当 lifecycle 操作の証拠（永続監査レコード）が欠けている。オペレータは state_dir のディスク容量/権限を確認し、欠損期間の操作を外部記録（runbook 試行記録 §6  スタイル）で補完するまで、当該モデルの switch/recover を慎重に進める（quarantine 判定は supervisor の fail-closed 経路が保持する）。
- journal 破損（`JournalCorruption`）は従来どおり読取 fail-closed（§7.2）。

