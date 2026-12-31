# ADR-RH-002: lease と生命周期状態の永続ストア

日付: 2026-12-31 / 状態: 承認

## 決定

- GPU lease と lifecycle 状態は `var/db/` 配下の **SQLite**（既存 `infrastructure/persistence/sqlite_store.py` の migration パターンを再利用）に永続化する。イベント監査は追記型 JSONL（`var/logs/`）とする。
- lease は取得時に **epoch（fencing token）** を発行し、store への全書込みは epoch 一致を要求する。stale epoch の操作は拒否（既存 `GpuLease` の token 検証を store 境界まで引き伸ばす）。
- ストア実体は port 経由で注入し、domain は SQLite に依存しない（[依存規則](../../../docs/architecture/DIRECTORY_STRUCTURE.md)）。

## 理由

- 現行 `GpuLease` はメモリ内・単プロセスで、router/worker/supervisor が別プロセス组成的ためプロセス横断の排他が不足する。
- SQLite は既存資産（migration・backup/restore テストあり）で、追加依存なし。原子置換 checkpoint パターンは `supervisor.py` に実例がある。

## 帰結

- cross-process fencing のテストは fake clock＋2インスタンス併用で決定論的に書く。
- 実機GPUのVRAM照合は fake nvidia-smi 出力で検証し、実機検証は承認ゲート。
