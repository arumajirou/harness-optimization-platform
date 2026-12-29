# Qwen4 の推論を速くする

RTX 5070 Ti（16GB）1枚で、Swift-Qwen4-35B-A3B（NVFP4）を Basalt で動かす環境が対象です。
2026-12-29 に、公開されている高速化手法を論文と配布元で確かめ、比較の道具を作りました。

**状態: 道具は実装済み、実機での比較は未実行です。この文書の「期待」は、どれもこの環境で測った値ではありません。**

## 結論

1. 返答時間の約96%は、文章を1トークンずつ生成する時間です。入力を読む時間は約4%です。
2. 入力の約96%は、すでに前回の計算結果を再利用しています。KVキャッシュの再利用を増やす手法で減らせるのは、最大でも時間の4〜9%です。
3. 生成を速くする方法のうち、答えを書くモデルを変えずに試せるものは3つです。先読みモデルの差し替え、Basalt の更新、起動設定の変更です。
4. 16GB の GPU に2つ目のモデルが必要な手法や、対応エンジンが違う手法は、今の環境では採用しません。

## 今の時間の使い方

2026-12-28 の Basalt のログから、4回の自動実装（1,982リクエスト）を集計しました。

| 項目 | 値 |
|---|---|
| 入力を読む時間 | 624秒（4.2%） |
| 生成する時間 | 14,224秒（95.8%） |
| 生成の速さ | 310.9 tok/s |
| 先読みの採用率 | 64.6% |
| 再利用できた入力 | 1.013億トークンの95.8% |
| GPU に置けているモデルの専門家（expert） | 67%（残りはメインメモリー） |
| expert のヒット率 | 94〜99% |

- 同じ日の全5,714リクエストでは、入力を読む時間は8.9%でした。
- 別の会話に移ったあと、35万〜39万トークンを読み直して52〜57秒かかった例があります。平均では小さくても、対話で使うときは目立ちます。
- 4回の途中で KV の形式が fp16 から int8 に変わっています。この表で形式どうしの速さは比べられません。

## 試すもの

設定は [basalt.toml](../../configs/experiments/speculation/basalt.toml) にあります。試すたびに1か所だけを変えます。

| 段階 | id | 変えるもの | 試す理由 | 準備 |
|---|---|---|---|---|
| flags | `draft-mtp` | 先読みを MTP に替える | GPU メモリーが約0.5GB空き、expert を多く置ける | なし |
| flags | `spec-16` | 先読みの上限を8から16にする | 書き換えなど、当たりやすい出力で効く可能性がある | なし |
| flags | `kv-nvfp4` | KV を int8 から NVFP4 にする | 配布元の RTX 5090 の測定で会話が494から540 tok/s。精度はわずかに落ちる | なし |
| flags | `ple-ram` | 単語の表を SSD から RAM に移す | 配布元の測定はこの設定。RAM を約10.7GB使う | なし |
| flags | `all-cores` | CPU をコア0〜7に限る設定を外す | RAM 側の expert は CPU が計算する | なし |
| flags | `park-16g` | 前の会話を RAM に16GBまで残す | 会話を切り替えたあとの読み直しを減らす | なし |
| drafter | `draft-agent` | 先読みモデルを差し替える | 下の説明を参照 | 0.8GB の取得と約35GB の空き |
| engine | `engine-new` | Basalt 0.12.0 | 配布元の RTX 5090 の測定で約7%速い。空きの少ない 5070 Ti で約2%という報告もある | 別のフォルダーへの導入 |
| engine | `engine-agent` | 0.12.0 と Agent 版の先読みを一緒に使う | 別々の伸びは足し算できないため | 上の2つ |

### 一番の候補: 開発作業向けの先読みモデル

[dari-ai/Qwen4-35B-A3B-DFlash2-Agent](https://huggingface.co/dari-ai/Qwen4-35B-A3B-DFlash2-Agent)（Apache-2.0）は、今使っている種類の先読みモデルを、開発作業とツール呼び出しで追加学習したものです。
構成とテンソル名は元と同じです。先読みは本体のモデルが1つずつ確かめるので、先読みモデルを替えても、本体の重みと答えの分布は変わりません。

モデルカードにある、1回の先読みで採用されたトークン数です。

| 種類 | 元の先読みモデル | Agent 版 |
|---|---|---|
| 開発エージェントの返答 | 3.41 | 5.58 |
| ツール呼び出し | 3.20 | 5.25 |
| 会話 | 2.73 | 2.79 |
| コード | 4.39 | 4.44 |
| 書き換え | 5.79 | 5.91 |

これは元の Qwen4 での値です。Swift-Qwen4 は追加学習で書き方が変わっているので、同じだけ伸びるとは限りません。

## 手法ごとの判定

「今は使わない」は、手法そのものが悪いという意味ではありません。

| 手法 | 確かめたこと | 判定 |
|---|---|---|
| [SpecReason](https://arxiv.org/abs/2504.07891) | 論文の速度は1.4〜3.0倍。48GB の GPU 2枚で、32B と1.5B の2モデルを使用 | 今は使わない。2つ目のモデルを置く GPU メモリーがない |
| [Lookahead Reasoning](https://arxiv.org/abs/2506.19830) | 単独で1.04〜1.71倍、n-gram の先読みと合わせて最大2.11倍。H100 8枚で、下書き用と判定用のモデルも使用 | 今は使わない。同じ理由 |
| [ThreadWeaver](https://arxiv.org/abs/2512.07843) | 並列に考えるよう学習したモデルが必要 | 今は使わない。対応する Qwen4 が見つからない |
| [Nightjar](https://arxiv.org/abs/2512.22420) | 同時に多くの要求が来るサーバーで、先読みの長さを負荷に合わせる | 今は使わない。同時に1件の使い方での結果がない |
| Speculators、P-EAGLE、DSpark | vLLM 用。確認できた測定は A100 と別のモデル | 今は使わない。Qwen4 用の P-EAGLE と DSpark は見つからない |
| DFlash 2 | Basalt が対応し、今も使っている | **使用中。Agent 版への差し替えを試す** |
| n-gram による先読み | Basalt では suffix-draft として既定で有効 | 使用中 |
| LMCache、CacheBlend | vLLM と SGLang に対応。Basalt には対応しない | 今は使わない。入力を読む時間が全体の4〜9%しかない |
| Basalt の会話キャッシュ | 前の会話を RAM に残せる | **試す（`park-16g`）** |
| TurboQuant（TensorRT-LLM） | 対象は RAM とディスクに移した KV。試作段階で、Qwen4 の確認結果がない | 今は使わない |
| Basalt の KV 4ビット化 | NVFP4 形式に対応 | **試す（`kv-nvfp4`）** |
| TriAttention（TensorRT-LLM） | 対応は SM100、103、107。5070 Ti は `sm_120` | 使えない |
| MoE の配置と先読み（MoE-Infinity、KTransformers など） | Basalt がよく使う expert を GPU に置き、使い方に合わせて入れ替えている。ヒット率は94〜99% | 今は使わない。エンジンを替えても伸びる余地が小さいという推測で、実測はしていない |
| 低ビットの Qwen4（STQ） | 3.0bpw は16GB に全部入る。元の Qwen4 用だけで、Swift 版はない | 今は使わない。モデルが変わるので、質の比較が別に必要 |
| 層の省略（LayerSkip、CALM、DEL） | 専用の学習か、エンジンの改造が必要 | 今は使わない。資料は詳しく確かめていない |

## 測り方

- 方式ごとに Basalt を1つだけ起動し、同じ問題を同じ順に解かせます。待ち受けるのは PC の中（127.0.0.1）だけです。
- 問題は7種類です。コードの書き換え、ツール呼び出し、新しいコード、計算、日本語の文章、約10万トークンの長い文脈、会話の切り替えです。
- 問題は番号から自動で作ります。私的な文章やコードは送りません。書かれたコードは文法だけを調べ、実行しません。
- 2周目は方式の順番を逆にします。GPU の温度などによる変化が、特定の方式だけに有利にならないようにするためです。
- 速さは、同じ問題での1トークンあたりの生成時間で比べます。95%の範囲が1倍をまたぐときは「差は不明」とします。
- 速くても、正解が減った方式は採用しません。正解率、正解1つあたりの秒、入力を読む時間も一緒に表示します。

## 手順

Python 3.12 以上が必要です。パスは自分の PC のものに置き換えてください。

```bash
export SPEED_BASALT=/path/to/basalt
export SPEED_PACK=/path/to/Swift-Qwen4-35B-A3B-NVFP4.basalt

# 起動せずに、使うコマンド、GPU の空き、ポートを確かめる
scripts/speculation/compare.sh check --stage flags

# 測る。60分で区切り、同じコマンドで続きから再開できる
scripts/speculation/compare.sh run --stage flags --out var/speculation/run1 --minutes 60

# 結果を見る
scripts/speculation/compare.sh report --out var/speculation/run1
```

- `run` は、GPU のメモリーが1GB より多く使われていると始めません。**先に普段の LLM サーバーを自分で止め、終わったら戻してください。** この道具は、自分が起動したサーバーだけを止めます。
- 測定中に OpenCode を使うと、llama-swap が普段のサーバーを起動しようとします。測定中は使わないでください。

### 止めて、測って、必ず戻す

`measure.sh` は、普段のサーバーを止め、時間の上限まで測り、最後に普段のサーバーを起動してモデルを読み込みます。
systemd が見張るので、途中のエラーや強制終了、時間切れのときも元に戻します。PC の電源が切れたときは対象外です。

```bash
export SPEED_SERVICE=普段のサーバーの systemd ユーザーサービス名
export SPEED_LOAD_URL=普段のモデルを読み込ませる URL
SPEED_MINUTES=75 scripts/speculation/measure.sh start var/speculation/run1

# 進み具合と、途中の比較表（GPU は使わない）
scripts/speculation/compare.sh progress --out var/speculation/run1 --watch 5

# 手で元に戻すとき
systemctl --user stop qwen4-speed
```

### 準備と公開

先読みモデルを差し替えた版は、次のコマンドで作ります。元のモデルファイルは読むだけで、書き換えません。

```bash
scripts/speculation/prepare_drafter.sh "$SPEED_BASALT" "$SPEED_PACK" \
  /path/to/Swift-Qwen4-Agent.basalt /path/to/download
export SPEED_PACK_AGENT=/path/to/Swift-Qwen4-Agent.basalt
scripts/speculation/compare.sh run --stage drafter --out var/speculation/run1
```

公開する結果は、返答の本文や PC のパスを含まない形で書き出します。

```bash
scripts/speculation/compare.sh export --out var/speculation/run1 --to results/20261229-qwen4-speed
export PYTHONPATH=src
python -m optimizer_platform.interfaces.cli.study check results
python -m optimizer_platform.interfaces.cli.study report results
```

HTML の見方は[測定結果の置き場所と HTML レポート](STUDY_REPORTS.md)にあります。
HTML の表は、返答が終わるまでの時間を比べます。返答の長さに左右されない1トークンあたりの速さは、その要約に入ります。

## 採用と戻し方

1. 「速い」になった方式だけを候補にします。
2. 複数あるときは、組み合わせを新しい `[[variants]]` として足し、もう一度比べます。別々の伸びを足し算してはいけません。
3. llama-swap の設定を控えてから、起動コマンドの該当箇所だけを変えます。
4. 問題があれば、控えた設定に戻します。元のモデルファイルと Basalt は残っているので、設定を戻すだけで済みます。

## 確かめていないこと

- 上の候補は、どれもこの PC ではまだ測っていません。
- 道具は、偽のサーバーと、Basalt 自身の模擬エンジンで確かめました。模擬エンジンは速度の値を返さないので、実際の Basalt の速度記録を読む部分は、ソースで項目名を確かめただけです。
- `prepare_drafter.sh` は実行していません。Basalt 0.10.0 のソースに `--splice` と `--drafter` の組み合わせがあることは確かめました。
- 自動で作った短い問題の結果です。採用する前に、実際の開発カードでも確かめる必要があります。

## 出典

- Basalt: <https://github.com/jesdga95/basalt>。ソースは `a4cfc94`（0.10.0）と `f3f0a0d`（0.12.0 の後）で確かめました。
- 論文: SpecReason 2504.07891、Lookahead Reasoning 2506.19830、ThreadWeaver 2512.07843、Nightjar 2512.22420
- 道具のコード: [integrations/speculation](../../src/optimizer_platform/integrations/speculation/)
