# UDEO v1.0 KPI Report (2027-01-02)

## 進捗率（分母固定）

- OSS候補: 51件（OSS_COMPARISON.csv）→ REUSE 13 / REJECT 34 / BLOCKED 4 / ADOPT 0 = 分類完了 47/51 (92%)、BLOCKED 4件は承認待ち
- パイプラインタスク: 8件（TASK_DAG.json）→ DONE 5 / IN_PROGRESS 1 / PENDING 2
- 新規ツール導入: 0件（ミッション方針どおり実測成果のみ）

## 実測改善（同一SHA 2d68dde、32コア、Basalt常駐下）

| 指標 | 値 | 出典 |
|---|---|---|
| 全pytest（serial、3回） | 146.85 / 145.66 / 145.35 s（中央 145.66） | BENCHMARK_BASELINE.json |
| 全pytest（xdist -n4、2回） | 56.28 / 56.65 s（中央 56.46） | 同上 |
| **改善率** | **−61.2%**（145.66→56.46 s、exit 0 両腕） | OPT-01 |
| テスト収集 | 1608件 / 0.35 s | 同上 |
| 対象範囲テスト（tests/unit/modules） | 28.54 s | 同上 |
| MAXRSS（全スイート） | ~100 MB | 同上 |

注意: 前回master中央値72.5sは1212–1228件スイート時の値のため、現行1608件とは Wall time 比較不能。本ファイル内の同一SHA間比較のみ有効。

## 環境修復（PHASE 2、無断削除なし）

- aider-chat / axoniq / codegraphcontext: 破損uv環境を復旧（aider 0.86.2、axon、cgc 全OK）
- glances: pipx重複を uninstall、uv tool 4.5.5 一本化（symlink正常化）
- ruff/mypy/ty: /mnt/e tmp venv symlink → 固定バージョンの安定 uv tool へ移設
- ast-grep/sg: ~/.local/bin/sg リンク不在を確認 → 実衝突なし（OS sg /usr/bin/sg 維持）
- optimizer-platform: gitignore済み egg-info 残骸のみ削除
- ディスク: / 97%（34G空）、uv cache 13G は prune 実施不可（別プロセスがロック保持）→ BLOCKED記録

## NOT_RUN / BLOCKED

- LLMメトリクス（TTFT/TPS/P50/P95、トークン数、モデルロード回数）: NOT_RUN — Basalt常駐でGPU禁止範囲
- SBOM: NOT_RUN — Syft未導入（承認待ち）
- actionlint/zizmor: BLOCKED（導入承認待ち）
- PR #57/#59/#65: MERGEABLEだが merge 未承認 → 実施せず
- 独立Judge: 外部依存 → 本hostで実施不可

## 終了コード

- pytest full serial: 0 / xdist: 0 / collect: 0
- uv tool install（aider/axoniq/cgc/ruff/mypy/ty）: 0
- uv cache prune: 124（lock timeout）