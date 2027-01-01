# deploy/systemd — テンプレートのみ（実行・deploy 禁止）

このディレクトリは systemd unit の**テンプレート**であり、リポジトリ内では生成・静的検証のみを行う。
実機への配置・`systemctl` 実行・本番 deploy は承認ゲート対象（仕様 §8）。

- `model-worker@.service`: モデルごとのワーカー単位。生命周期操作は Runtime Supervisor CLI のみ（[ADR-RH-003](../../docs/adr/2026-12-31-RH-003-systemd-ownership.md)）。`KillMode=mixed`、所有PIDは sidecar。
- `opencode-router.service` / `hermes-router.service`: router 単位。worker への依存辺（`BindsTo`/`PartOf`/`Requires`/`Wants`）を**持たない** — router 再起動が健康な worker を終了させない構造保証。
- 静的検証: `PYTHONPATH=src uv run pytest tests/unit/tools/test_systemd_units.py -q`、または `python scripts/gen_systemd_units.py deploy/systemd`（違反行を表示）。
