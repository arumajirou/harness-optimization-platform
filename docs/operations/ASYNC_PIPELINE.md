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