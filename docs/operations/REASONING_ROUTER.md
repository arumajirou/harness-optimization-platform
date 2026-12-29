# 決定論的推論ルーターと予算提案(Task Packet: reasoning-router)

状態: **提案・準備のみ。本番自動有効化なし**(未検証機能の本番自動有効化禁止)。
GPU 検証は未承認のため、ベンチマークは `configs/experiments/reasoning_router/arms.toml` まで準備して停止。

## ルーター(modules/reasoning/router.py)

モデルの自己選択(r13)に依存しない決定論的分類器。カテゴリは r13 と
choose-python 研究(results/20261229-choose-python)の group(calc/dates/gate/trace/plan)を再利用。

| モード | 契機 | 例 |
| --- | --- | --- |
| SIMPLE_NATIVE | 小的な四則演算の正则 | 17 × 23 |
| PYTHON_FIRST | 計算・個数・合計・確率・素数・組合せ・DP・探索・照合 | 100万以内の素数の合計 |
| PYTHON_ASSISTED | 計算 + 検証(assert・独立アルゴリズム・不変条件) | 個数を計算し検証せよ |
| HYBRID | 計算 + 意味(説明・解釈) | 計算し意味を説明せよ |
| COMPLEX_NATIVE | 説明・設計・責務・判断・要約 | Protocol と ABC の違い |

低信頼度(confidence < 0.34)または信号なしの場合は安全フォールバック
COMPLEX_NATIVE を返し、program 実行を強制しない。全 decision は
`auto_enabled=False`(実行有効化は呼び出し側の決定)。

**注意**: choose-python の「事後集計 240/250」は記録を組み合わせた計算であり、
実測性能として扱わない(研究の limitations 原文どおり)。実測は腕比較ベンチマーク(A-E)で行う。

## 言語ガード(modules/reasoning/language_guard.py)

最終回答は日本語または英語。検出のみで再生成は起動しない(無限再生成禁止)。

- Hangul → ko 違反。
- 簡体字专用字(计结论验经见贝门问闻说对读鸟鱼马兰产为)または中国語功能字
  (的了吗这那很又)→ zh 違反。日本語漢字(計結論験独組経…)は対象外なので、
  漢字のみの日本語表現を中国語と誤判定しない。
- 仮名あり → ja。漢字のみ・中国語マークなし → ja(誤判定しない)。それ以外 → en。

## 予算提案(configs/experiments/reasoning_router/budget_policy.toml)

候補: 512 / 1024 / 2048 / 4096 / 8192 / 12272。**本番設定ではない**。
thinking-depth plugin の状態機械(失敗→増額、成功→減額、停滞→再計画)は維持し、
難易度別予算は初回呼び出しの初期予算にのみ作用させる想定。

### 旧ログ分析(~/qwen4-logs/thinking-depth.jsonl, 129 行, 2026-12-29 実測)

| reason | n | 平均予算 | capped | 平均トークン | 超過 |
| --- | --- | --- | --- | --- | --- |
| failure | 8 | 12272 | 0 | 282 | 0 |
| normal | 106 | 4096 | 10 | 1126 | 9(+16) |
| start | 14 | 11417 | 2 | 4074 | 2(+16) |
| stuck | 2 | 2048 | 1 | 1985 | 1(+16) |

- 超過は定数 +16 のみ(300→316, 2048→2064, 4096→4112, 12272→12288)。原因は未確定
  (Basalt 先読み draft 上限 8/variant 16 と整合するが、確定にはサーバー側カウンタと制御実験が必要)。
- normal  turn の平均使用は予算の 27%(1126/4096)、failure turn は平均 282/12272。
  一律 DEEP は headroom が過大で、難易度別初期予算削減の根拠になる(実測はベンチマーク待ち)。
- budget=300 の行が 1 件(plugin の定数にない値。出所未調査)。

## Python 効率化(Task 4)

独立した数値課題のみ 1 回の python_reason 呼び出しに批量(Phase 2 で 6 課題 1 呼び出しを実証)。
条件: 同時実行 1、合計 20 秒以内、出力 20,000 文字以内。検証は assert・独立アルゴリズム・不変条件。

## ベンチマーク準備(Task 6)

arms.toml: A 固定予算 / B 既存 Auto / C Auto+自己選択(r13) / D Auto+ルーター /
E 難易度別予算+ルーター+批量。指標: 正答率、思考/出力/入力トークン、TTFT、デコード TPS、
P50/P95、総時間、ツール呼び出し、エラー・再試行、VRAM/RAM。既知問題=回帰、未知問題=独立評価(答え非記録)。
**GPU 未承認のため未実行**。

## python_reason 監査(Task 1)

ソース: ~/.config/opencode/plugins/python-reason/index.ts(グローバル plugin、リポジトリ外)。

- 隔離: bwrap --unshare-all --die-with-parent --new-session --clearenv。ro バインドは
  /usr /lib /lib64 /bin /etc/ld.so.cache とスクリプトのみ。--dev /dev のため GPU ノードなし。
- 隔離失敗経路: bwrap 不在→REFUSED、probe(print(6*7)=="42")失敗→REFUSED、ロック競合→REFUSED、
  100KB 超過→REFUSED。ホストフォールバック経路は存在しない(isolated=False は露出しない)。
- プロセス回収: --die-with-parent + timeout 20(exit 124)+ RLIMIT_CPU 21。Phase 2 実測で残留なし。
- 上限: 出力 20,000 文字截断、stderr 末尾 700、RLIMIT_AS 2GB(実測 2147483648)、FSIZE 1MB、
  NPROC 1024(**実 UID 単位の粗い上限**。厳密には pids cgroup=root 要。コード内注記済み)。
- 権限: env クリア(実測 2 キー)、/home/az・~/.ssh 非視認(実測)。
- Scanner: 本リポジトリの新規モジュールは ruff(check 通過、exit 0)。plugin(TS)は bun 構文检查(Phase 2)。
  bandit/semgrep/osv-scanner は未導入(インストール禁止)→未実施と明記。

## 検証(固定 SHA は push 後の report 参照)

```bash
# 隔離 pytest(worktree を ro バインド、ホスト Python 実行なし)
WT=<worktree>; PY=$(command -v python3)
bwrap --unshare-all --die-with-parent --new-session --clearenv \
  --ro-bind-try /usr /usr --ro-bind-try /lib /lib --ro-bind-try /lib64 /lib64 \
  --ro-bind-try /bin /bin --ro-bind-try /etc/ld.so.cache /etc/ld.so.cache \
  --proc /proc --dev /dev --tmpfs /tmp --ro-bind "$WT" "$WT" --chdir "$WT" \
  env PYTHONPATH=src PYTHONDONTWRITEBYTECODE=1 "$PY" -m pytest \
  tests/unit/modules/test_reasoning_router.py tests/unit/modules/test_language_guard.py \
  -p no:cacheprovider -q
ruff check src/optimizer_platform/modules/reasoning/ tests/unit/modules/test_reasoning_router.py tests/unit/modules/test_language_guard.py
```
