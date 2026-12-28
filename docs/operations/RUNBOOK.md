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
| モデルサーバー | `model-server ensure --config <json>` | `state`（例: already_running）/`attempts`/`pid`。PID は `<log_path>.pid`、出力は `log_path` |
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
- Docker 等の実隔離・GPU・live training は個別承認ゲート对象で、runbook の範囲外。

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
   実障害での復旧時間計測: **未定**（live 運用後、P09 と together）。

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