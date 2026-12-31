# ランタイム強化 セキュリティ・権限監査（2026-12-31）

対象: `feat/runtime-hardening-20261231`（基点 `9ce8d8f`）の新增分。基準: 仕様 §3/§8、[AGENTS.md](../../AGENTS.md)、[ADR-RH-005](../adr/2026-12-31-RH-005-audit-events.md)。

## 1. 権限境界

| 境界 | 機構 | 証拠 |
|---|---|---|
| 生命周期操作は supervisor のみ | `RuntimeSupervisor` が `WorkerControl` を唯一所有。CLI 以外から unit 操作する経路を設計上持たせない | [runtime_supervisor.py](../../src/optimizer_platform/modules/operations/runtime_supervisor.py)、tests/e2e/test_runtime_lifecycle_cli.py（fake 注入） |
| router は worker を所有しない | router unit に `BindsTo/PartOf/Requires/Wants` の worker 依存辺不在を静的検査 | deploy/systemd/*.service、tests/unit/tools/test_systemd_units.py |
| 所有プロセスのみ停止 | `stop_model` は supervisor が起動した unit のみ stop。無関係 GPU プロセスへの kill 経路は存在しない（nvidia-smi/kill 呼び出しなし） | grep 検査: 新規モジュールに `kill`/`nvidia-smi` 呼び出しなし |
| GPU 排他・fencing | `PersistentGpuLease` の epoch token 不一致拒否、exclusive budget | tests/unit/modules/test_gpu_lease_store.py、tests/integration/test_lease_store_sqlite.py |
| systemd 実行禁止 | `deploy/systemd/` はテンプレートのみ。配置・`systemctl` 実行・deploy は承認ゲート | deploy/systemd/README.md |

## 2. 秘密情報

- 監査イベントは `password|token|secret|api_key` キーを `REDACTED` 化（tests/unit/modules/test_runtime_audit.py::test_secret_fields_redacted）。
- OpenCode 認証は既存方針どおり環境変数 `OPENCODE_SERVER_PASSWORD` 参照のみ（[opencode_transport.py](../../src/optimizer_platform/modules/operations/opencode_transport.py)）。新規コードに秘密リテラルなし。
- 設定 JSON（runtime.json）はモデル名・SHA256・予算・パスのみ。秘密を要求するキーを定義していない。
- 証跡（var/runs/）に秘密なし。`full-suite.log` 等はテスト出力のみ。

## 3. 実行権限・副作用の范围

- 新規 CLI `runtime` は `subprocess` を `SystemdWorkerControl` 内ののみ使用（prefix は設定注入、既定 `systemctl --user`）。テストは `_build_workers` フックで fake 注入し、systemd を一切実行しない。
- 既存テスト・既存サービス・GPU ドライバには触れていない（変更ファイル一覧は RUN_LOG 参照）。
- DB: 新規 `lease.sqlite3` は `var/db` 相当の `state_dir` 配下に作成。既存 DB 内容変更なし。

## 4. 既知の環境所見（非セキュリティ）

- `/mnt/e/huggingface/tmp` 配下で setgid ビットが `chmod` で消えず、`test_the_database_is_private` が環境起因で fail（基準 SHA のクリーン worktreeでも再現。本変更と無関係）。

## 5. 未監査（承認ゲート）

- 実 systemd への unit 配置、実 Basalt/モデルでの起動・復旧、GPU VRAM 実測照合、実 router（OpenCode/Hermes Desktop）での疎通 — すべて NOT_EXECUTED（仕様 §8/§10）。
