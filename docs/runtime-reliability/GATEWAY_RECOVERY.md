# GATEWAY_RECOVERY — Phase 3: loto-harness-gateway 起動失敗の独立障害解析
対象: `loto-harness-gateway.service`（systemd --user、enabled）。状態: failed（Result: exit-code）since 2027-01-01 10:02:29 JST、Main PID code=exited status=2/INVALIDARGUMENT、restart counter 6 で StartLimitBurst（5/300s）到達。
独立性: 本障害は Phase 2（GPU lease）と無関係。GPU 関与なし、純粋なファイルシステムサンドボックス問題。

## 根本原因（実測、読み取り専用検証）
1. unit 実体（`systemctl --user cat`）: `ProtectSystem=strict` + `ProtectHome=read-only` + `ReadWritePaths=/mnt/e/env/ts/loto_forecast_platform-harness-20260804-194725/artifacts`（旧 worktree の artifacts のみ）。
2. `scripts/harness/run_gateway.sh` は `exec uv run --extra harness loto-harness serve` → uv は キャッシュ `~/.cache/uv` に書き込む必要がある。
3. sandbox により `/home/az/.cache/uv` が読み取り専用 → journal 実測（10:02:14 / 10:02:19 / 10:02:24、計 5 回）:
   `error: Could not acquire lock` / `Caused by: Read-only file system (os error 30) at path "/home/az/.cache/uv/.tmpXXXX"` → exit 2 → burst cap → failed。
4. 副次所見（同一 unit）: (a) WorkingDirectory / EnvironmentFile / ExecStart 引数が旧 worktree パス（実在確認済み）を指す; (b) unit 注释は port 17200 が beellama_manager と競合と指摘。提案 config は 2026-08 に作成されており（`artifacts/harness/runtime-enable-resume/20260805-003151/PROPOSED_GATEWAY_CONFIG.yaml`、`port: 18471`）、現行 `gateway.yaml` は 2026-08-05 時点で既に 18471 — port 変更は本 mission の変更ではない（judge round-2 N4 で訂正）。unit 自体は port を設定していない。

## 修復候选（提示のみ・未適用）
**承認ゲート: unit 編集・サービス restart は未実行（無承認の systemd restart 禁止）。他健康サービス（beellama_manager 等）も無停止。**
- 案 A（最小）: `ReadWritePaths=` に `/home/az/.cache/uv` を追加。host キャッシュへの依存が残る。
- 案 B（推奨・自己完結）: `Environment=UV_CACHE_DIR=/mnt/e/env/ts/loto_forecast_platform-harness-20260804-194725/artifacts/uv-cache` を追加し、同ディレクトを ReadWritePaths に列挙。host キャッシュ非依存、sandbox 方針を維持。
- 案 C（実行時 uv 依存を除去）: 承認済みの build ステップで `uv sync` により venv を事前構築し、ExecStart を `.venv/bin/loto-harness serve` に変更。起動時間の短縮・ネットワーク非依存。
diff 例（案 B）:
```
 Environment=LOTO_HARNESS_CONFIG=...
+Environment=UV_CACHE_DIR=/mnt/e/env/ts/loto_forecast_platform-harness-20260804-194725/artifacts/uv-cache
-ReadWritePaths=<old>/artifacts
+ReadWritePaths=<old>/artifacts <old>/artifacts/uv-cache
```
（適用時は旧パスの是正と port 17200→18471 の config 変更も同一承認に含めること。）

## 検証状態
- 根本原因: **VERIFIED**（journal + unit 実体 + script 実体、読み取り専用）。
- 修復の動作検証: **NOT_RUN**（unit 編集・restart = 承認ゲート）。
- GPU 実機テスト: 該当なし（本障害は GPU 無関与）。