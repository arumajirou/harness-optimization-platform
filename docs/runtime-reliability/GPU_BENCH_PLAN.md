# GPU_BENCH_PLAN — 実行計画と Manifest（NOT_RUN・承認ゲート）

**Status: NOT_RUN。** GPU 実行はミッション承認ゲート対象。保護スタック（Basalt 3094837:19214 = 本エージェント推論基盤、GPU ~97%）の無停止・無干渉が絶対条件。本ファイルは実行計画とコマンド Manifest のみであり、実測値を contains しない。過去測定値の流用もしない。

## 1. 目的（ミッション §6 測定対象）

| 指標 | 種別 | 実施可能性 |
|---|---|---|
| Router dispatch latency P50/P95/P99 | GPU+router 実機 | 承認後 |
| Lease acquisition latency | CPU-only microbench | **実施済み**（下記 §3、保護スタック外 tmp dir） |
| Lease contention (N プロセス競合) | CPU-only | **実施済み**（同上） |
| Recovery duration | 状態機械テストで代用済み（実機復旧は承認後） | 部分 |
| Duplicate load request count / Unload count / Failed recovery count | テストでシナリオ検証済み（lease.py/protection.py） | 部分 |
| Memory usage | CPU-only プロセス計測可 | 承認後（GPU プロセス伴うため） |

## 2. 承認前条件（すべて必要）

1. GPU 実機検証の明示承認。
2. 保護スタックのスケジュール（Basalt 停止を伴う場合、さらに公式実装確認 + loto 側承認）。
3. ベンチ用モデル/アダプタの決定と VRAM 予算（現行 15186/16303 MiB 使用下の空き検証）。
4. 計測手法の固定（同一条件比較、warmup、反復数、外れ値処理）。

## 3. CPU-only で実施済みの部分（GPU 不要・記録）

lease acquisition/release latency と競合は `GPULeaseAuthority` を tmp dir で反復実行する microbench で計測（結果は FINAL_ACCEPTANCE_REPORT.md §性能）。これは GPU/本番 lock に一切触れない。

## 4. Manifest（承認後に実行するコマンド案・未実行）

```bash
# 前提: 承認済み・保護スタック確認済み・専用ベンチポート
# router dispatch latency (P50/P95/P99): bench dispatch × N, percentile 計算
# lease acquisition latency: scripts/ 内 bench (新規・承認後作成)
# contention: N プロセス同時 acquire → winner 1 確認 (テストで CPU 版已検証)
# recovery duration: 状態機械遷移実計測
# memory: /proc/<pid>/status 読み取り計測
```

**禁止事項（本計画でも有効）**: GPU ドライバ変更、無断モデルロード/アンロード、既存 lease 強制解除、Basalt/Router 再起動。

## 5. 2027-01-02 status

All GPU and production measurements remain **NOT_RUN**: load latency, unload latency, TTFT, TPS, P50/P95, peak VRAM, VRAM release latency, duplicate load count, unintended unload count, and recovery latency. No manifest command above was executed.
