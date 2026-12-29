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
- arm E: 検証済み experience memory のみ予算へ反映、未検証は無視、makespan は D と同値。
- **既知の範囲制限（レビュー記載）**: `cancel(job_id)` は wrapper タスクごと取消するため
  同一 DAG の他 job にも影響する（job 単位取消は未実装）。同時実行 DAG は 1 つのみ
  （`_current` 単一スロット）。複数 DAG / job 単位取消が必要になる時点で拡張する。

**実 GPU ベンチマーク用コマンド（別承認・未実行）**:
```bash
# 承認後にのみ: gpu_approved=true を設定し、実モデル・実 VRAM で実行
uv run --no-sync python -m optimizer_platform.interfaces.cli.async_pipeline --arm d  # CPU mock の再現
# 実 GPU arm E は configs/experiments/reasoning_router/arms.toml の GPU gate 承認後
```

**本番有効化 / ロールバック手順（提案・live 変更は別承認）**:
```bash
# 有効化: OpenCode plugin として adapter を読み込み（#52 ラウンド3 の手順）、
#   adapter の budgetWriter は defer のまま（単一書き込み規則）。
# ロールバック: rm ~/.config/opencode/plugins/reasoning-adapter.js
#   パイプライン本体は rm -rf src/optimizer_platform/modules/pipeline 等（文書冒頭）。
#   既存ソースファイルの削除をロールバック手段にしない（task 安全規則）。
```

## 検証レベルの峻別

- implementation verified: pytest（pipeline 41 件）+ 既存スイート非回帰
- mock runtime integration verified: 上記ベンチマーク/スケジューラテスト（fake clock + 実タイマー両方）
- live OpenCode integration: **未検証**（PR #52 ラウンド3の診断どおり分離機構不在 + 稼働 service）
- real GPU benchmark: **未承認**（CPU のみ；`arms.toml` gpu_approved=false 相当）
- production activation: **未実行**

## インストール / 受け入れ / ロールバック

```bash
# 受け入れ（CPU のみ、再現可能）
uv run --no-sync python -m pytest -q tests/unit/modules/test_pipeline_*.py tests/integration/test_pipeline_mock_benchmark.py
PYTHONPATH=src uv run --no-sync python -m optimizer_platform.interfaces.cli.async_pipeline --arm d
# ロールバック: 新規ファイルは modules/pipeline/ と CLI のみ。削除するだけで既存機能は無変。
rm -rf src/optimizer_platform/modules/pipeline src/optimizer_platform/interfaces/cli/async_pipeline.py \
       tests/unit/modules/test_pipeline_*.py tests/integration/test_pipeline_mock_benchmark.py
```

## 未対応（承認境界）

- OpenCode 2.6.5 の文脈 hook から別推論リクエストを開始する API は未確認（#53 AS01 の「前提を置くくなし」
  どおり、外部スケジューラ + 非同期 Job アダプタ（BoundedExecution/Scheduler）で互換を実装）。
- live 設定変更・service 再読み込み・実 GPU 実行・本番有効化は別承認。