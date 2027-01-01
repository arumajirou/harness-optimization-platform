# 非同期 GPU/CPU 推論パイプライン (Issue #53)

状態: **実装検証済み / モックランタイム検証済み**。live OpenCode 統合・実 GPU ベンチ・本番有効化は別承認境界。
基準: PR #52 の7モード推論コントローラ（`modules/reasoning`）を再利用。新規依存なし（stdlib asyncio/graphlib のみ）。

## アーキテクチャ（bounded contexts）

- `modules/pipeline/models.py` — Run/Task 集約、DAG 検証（graphlib）、状態遷移契約
  （PENDING→READY→RUNNING→VERIFYING→SUCCEEDED、終端状態は最終、RETRY_WAIT→READY は予算内のみ）、
  ResourceBudget（CPU≤8 / GPU=1 / writer=1）、FailureSignature（秘密 redact は `reasoning.memory._strip` 再利用）。
- `modules/pipeline/scheduler.py` — asyncio DAG スケジューラ：依存検証完了後のみ開放（不動点伝播）、
  cpu/gpu/writer セマフォ、read/write 競合の直列化、優先度+エイジング（飢餓防止）、
  max_concurrent バックプレッシャー、取消伝播、同一失敗2回/修復5回上限（`reasoning.recovery` 再利用）。
- `modules/pipeline/execution.py` — BoundedExecution：許可ツール集合外は実行前に拒否
  （ホスト Python / ctx_execute への降格なし）、冪等キャッシュ、タイムアウト時は
  process group の SIGKILL + 直接子 process の回収。
- `modules/pipeline/telemetry.py` — span 重複計算、redaction、原子的チェックポイント
  （tmp+fsync+os.replace）、再開時は RUNNING/VERIFYING/RETRY_WAIT を QUARANTINED（二重実実行なし）。
- `interfaces/cli/async_pipeline.py` — 再現可能ベンチマーク CLI（アーム a–d、実時計）。

## 受入マトリクス（Issue #53、すべてモックで検証）

| 基準 | 証拠 | 状態 |
|---|---|---|
| DAG 循環/欠落依存拒否 | test_pipeline_models | 検証済み |
| 依存の検証完了前に開始不可 | test_pipeline_scheduler（順序 span） | 検証済み |
| read/write 競合直列化 | test_pipeline_scheduler | 検証済み |
| GPU 単一ストリーム / writer 排他 | peak==1 アサート | 検証済み |
| 実重複 span > 0（時刻 Evidence） | benchmark overlap_gpu_cpu + real-timer test | 検証済み |
| 同期対照より短い fake-clock makespan | A=10 > D=6 | 検証済み |
| 未知/不可用ツール拒否・ホスト降格なし | test_pipeline_execution | 検証済み |
| タイムアウト後残留プロセス 0 | killpg+reap+ProcessLookupError | 検証済み |
| 同一失敗2回/修復5回 | recovery アサート | 検証済み |
| 再開時二重副作用 0 | quarantine テスト | 検証済み |
| 秘密検出 0 | redaction テスト + gitleaks | 検証済み |

## ランタイム統合（AS05、外部スケジューラアダプタ）

分離 OpenCode 実行は本ホストで unavailable（境界は下記「未対応」）。issue #53 の
フォールバックどおり **外部スケジューラ + 非同期 Job アダプタ** を `modules/pipeline/jobs.py`
に実装し、管理済みモック推論エンドポイント（127.0.0.1 一時的ポート）で検証した:

- `RuntimeAdapter`: dedicated イベントループスレッド + 非同期 Job API
  （`submit_dag` は即返し、`poll` / `retrieve` / `cancel` / `wait_state` / `wait_all`）。
  submit 時に権限を同期検証（許可集合外ツール / endpoint 無し → `ExecutionRefused`）。
- 推論: 単一ストリーム（gpu セマフォ 1 + 単一 executor）。ツール: `BoundedExecution`
  による並列実行。依存順序・read/write 直列化・single writer は scheduler が担保。
- `route_to_spec`: 7モード router（allowed から availability 構築）→ resource/tool spec。
  予算は payload の提案メタデータのみ（`reasoning_budget_tokens` を書かない →
  thinking-depth plugin が唯一の有効予算書き込み者、ソースガードテストで固定）。
- 重複 Evidence: 同期バリア（endpoint 初回リクエスト着地で tool を開放）+
  `time.monotonic` span 積で overlap > 0 を時刻 Evidence として証明（設定フラグ not）。
- arm E: 検証済み experience memory のみ予算へ反映（verified 記録の budget が実際に適用
  されることをテストで固定、未検証 99999 は不採用）、makespan は D と同値。
- **P0 修正（最終ラウンド）**: OpenAI 互換トランスポート（model/messages/options/stream/
  provider errors、`transport.py`）、原子的 single-DAG admission（同時 submit は
  `DagAdmissionError` で拒否）、GPU リース（cancel 後の HTTP リクエスト終了まで保持、
  終了確認不能なら quarantine + fail-closed）、submit 前検証（重複 id / invalid kind /
  欠落依存 / invalid resource class）、job 保持上限・決定的 shutdown。
- **Build/Auto 統合（P0-4 + 非同期受け入れ）**: `interfaces/cli/job_service.py` が Job API
  （submit/poll/retrieve/cancel）を HTTP 公開 + **実ツールレジストリ**
  （`build_tool_registry`: pin CLI サブプロセス、payload stdin、timeout は process group kill）。
  plugin は `jobServiceUrl` 設定時に routing 決定を Job API へ**非同期**委譲:
  - context hook は job 完了を待たずに即 return（bounded sweep のみ、proof 1）
  - 冪等キー（sessionID + task hash）で重複 hook から重複 submit を防止（proof 4）
  - 完了結果は後続 hook の sweep で model context へ **exactly once** 配送
    （delivery state: PENDING → DELIVERED、proof 5）
  - audit には生結果/秘密を出さず hash + state のみ（redact、proof 8）
  - 拒否ツールは submit 時 403 + execute.before 拒否で実行不能（proof 7）
  - enabled:false は元ワークフローを保持（proof 10）
  Node 受け入れ 8 件 + Job service 5 件 + 既存 13 件で検証。
- **既知の範囲制限（レビュー記載）**: `cancel(job_id)` は wrapper タスクごと取消するため
  同一 DAG の他 job にも影響する（job 単位取消は未実装）。同時実行 DAG は admission で
  1 つに固定（2 つ目の submit は 409/`DagAdmissionError`）。複数 DAG / job 単位取消が
  必要になる時点で拡張する。

**実 GPU 受け入れの単一再現コマンド（別承認・未実行・mixed CPU-tool/GPU ワークロード）**:
```bash
# 検証済み推論 endpoint（Basalt ローカルルータ）+ 検証済みモデル。承認後にのみ実行。
# 実ツールレジストリ（pin CLI サブプロセス）を接続し、CPU tool + GPU 推論の
# mixed DAG を受け入れる（inference-only smoke は置換済み）。
BASE_URL="http://127.0.0.1:18081/v1/chat/completions"
MODEL="swift-qwen4-35b-a3b-nvfp4-basalt-512k"
PYTHONPATH=src uv run --no-sync python -m optimizer_platform.interfaces.cli.job_service \
  --inference-url "$BASE_URL" --model "$MODEL" \
  --allowed-tools python_reason \
  --register-tool python_reason=optimizer_platform.interfaces.cli.reasoning_router \
  --tool-timeout 30 --port 18900 > /tmp/jobsvc.json &
JOB_URL=$(python3 -c "import json;print(json.load(open('/tmp/jobsvc.json'))['url'])")
# mixed DAG: CPU tool -> GPU 推論（依存）+ 並行 GPU 推論 1 件（単一ストリーム検証）
curl -s -X POST "$JOB_URL/v1/jobs" -H 'Content-Type: application/json' -d '{
  "specs": [
    {"task_id":"t1","kind":"tool","resource_class":"cpu","tool":"python_reason","payload":{"prompt":"bench"}},
    {"task_id":"g1","kind":"inference","resource_class":"gpu","deps":["t1"],"payload":{"prompt":"bench-1"}},
    {"task_id":"g2","kind":"inference","resource_class":"gpu","payload":{"prompt":"bench-2"}}
  ]}'
# 3) GET /v1/jobs/<id> の state 遷移で acceptance 判定
```

**promotion 基準（測定前に凍結済み — 変更は別レビュー要）**:
- 同一 mixed ワークロード・≥5 iterations で arm D/E の中央値 makespan が arm A比 **≥10% 短縮**
- **P95(D) ≤ P95(A)**（P95 悪化なし）
- 品質: `failures == 0`、`duplicate_executions == 0`、全 task SUCCEEDED
- GPU idle ≤ arm C の GPU idle + 5%
- TPS は arm C 比 ±5% 以内、TTFT を記録
- 測定コマンド: `python -m optimizer_platform.interfaces.cli.async_pipeline --arm {a,b,c,d,e} --iterations 5`

**グローバル GPU 排他（native + external）の境界**:
external スケジューラのリクエストは single-DAG admission + GPU リースで直列化
（テストで証明済み）。**native OpenCode 推論は plugin API から観測/直列化不能**
（リクエストゲート hook 不在）→ native+external のグローバル排他是ランタイム
サポート待ちの境界として文書化。external 経路の排他は完全実装・検証済み。

**本番有効化 / ロールバック手順（提案・live 変更は別承認）**:
```bash
# 有効化: OpenCode plugin として adapter を読み込み（#52 ラウンド3 の手順）、
#   jobServiceUrl オプションを Job service に向ける、budgetWriter は defer のまま
#   （単一書き込み規則: thinking-depth plugin が唯一の session 予算書き込み者）。
# ロールバック（非破壊・ソースファイル削除なし）:
#   1) plugin: opencode.json で {"enabled": false}（rollback-safe 経路をテスト済み）、
#      または plugin ファイルを plugins ディレクトリから退避（mv）。
#   2) Job service: プロセス停止（SIGTERM → 決定的 shutdown + リース drain/quarantine）。
#   3) コード: 機能ブランチのコミットを git revert（rm による削除はしない）。
```

## Basalt 統合（read-only テレメトリ + 整合、requirement 3/10/11）

- **Basalt が GPU 承認を所有する**（AdmissionQueue / slot 管理 / KV 承認制御 /
  /v1/status）。本 PR は**重複 GPU 推論スケジューラを実装しない**: GpuLease は
  クライアント側単一ストリームガード（HTTP 終了まで保持）、Basalt はサーバー側
  承認（slots 1/1）— 両者は層状（lease は Basalt 承认を代替しない）。
- `modules/pipeline/basalt.py`: read-only `/v1/status` フェッチャ +
  `CorrelatedSpan`（job id + monotonic span + Basalt リクエストカウンタ差分）。
  transport は `X-Job-Id` ヘッダで相関付与（未知ヘッダはサーバー是无視）。
- CLI `--basalt-status-url`: ベンチマーク前後の read-only テレメトリ
  （Basalt への変更なし、シミュレーションアームは HTTP 発行ゼロ = delta 0 を正直に報告）。
- 検証: 隔離 mock Basalt（status + chat dialect + 実カウンタ + 相関ヘッダ、
  7 テスト）。**実 GPU ベンチは別承認（未実行）** — requirement 12 どおり
  mock 検証を先に行っている。

## 検証レベルの峻別

- implementation verified: pytest（pipeline 単体 + 統合 + P0 ネガティブ + Job service）+ 既存スイート非回帰
- mock runtime integration verified: 上記ベンチマーク/スケジューラテスト（fake clock + 実タイマー両方）
  + Job service 実 HTTP 経路（submit/poll/retrieve/cancel）+ plugin 委譲（Node 21 件）
- live OpenCode integration: **未検証**（PR #52 ラウンド3の診断どおり分離機構不在 + 稼働 service；
  plugin 委譲は mock fetch + 実 Job service で検証、OpenCode 本体での実行は境界）
- real GPU benchmark: **未承認**（CPU のみ；`arms.toml` gpu_approved=false 相当）
- production activation: **未実行**

## インストール / 受け入れ / ロールバック

```bash
# 受け入れ（CPU のみ、再現可能）
uv run --no-sync python -m pytest -q tests/unit/modules/test_pipeline_*.py \
  tests/integration/test_pipeline_mock_benchmark.py tests/integration/test_pipeline_runtime_*.py \
  tests/integration/test_job_service.py
node --test tests/node/*.test.mjs
PYTHONPATH=src uv run --no-sync python -m optimizer_platform.interfaces.cli.async_pipeline --arm d
# ロールバック: 非破壊のみ（git revert コミット / plugin enabled:false / service 停止）。
# ソースファイルの削除をロールバック手段にしない（task 安全規則）。
```

## 未対応（承認境界）

- OpenCode 2.6.5 の文脈 hook から別推論リクエストを開始する API は未確認（#53 AS01 の「前提を置くくなし」
  どおり、外部スケジューラ + 非同期 Job アダプタ（BoundedExecution/Scheduler）で互換を実装）。
- live 設定変更・service 再読み込み・実 GPU 実行・本番有効化は別承認。