# 2つの Qwen4 を比べる: Swift 版と ThinkingCap 版

**状態: 道具は模擬サーバーで確認済み、実機での比較は未実行です。下の数字は配布元の値で、この環境で測った値ではありません。**

## 何が違うか

どちらも Qwen4-35B-A3B を「短く考える」ように学習し直したモデルです。大きさと構造は同じなので、1トークンを書く速さはほぼ同じはずです。
差が出るのは、考える長さと、答えの正しさです。

| 配布元の測定 | Swift | ThinkingCap |
|---|---|---|
| 思考の深さ xhigh、GPQA の正答率(元のモデル) | 87.17%(87.07%) | 84.22%(86.99%) |
| 同じ測定の平均トークン数(元のモデル) | 5,702(7,702) | 4,009(7,617) |
| 思考の深さ low、GPQA の正答率(元のモデル) | 82.22%(84.24%) | 78.35%(記載なし) |

- 出典: [Swift](https://huggingface.co/ukisai/Swift-Qwen4-35B-A3B)、[ThinkingCap](https://huggingface.co/bottlecapai/ThinkingCap-Qwen4-35B-A3B)、[ThinkingCap の Basalt 版](https://huggingface.co/bottlecapai/ThinkingCap-Qwen4-35B-A3B-Basalt)。
- 別々の会社の測定なので、差は目安です。同じ条件で2つを直接比べた公開データは見つかっていません。
- ThinkingCap を low で使うと、7種類の平均の正答率は 69.99% で、元のモデルの low(73.75%)より低くなります。

## GGUF ではなく Basalt 版を使う理由

GGUF は llama.cpp 用です。普段の Swift は Basalt で動いているので、GGUF と比べると、モデルの差とエンジンの差が混ざります。
ThinkingCap の配布元は Basalt 0.8.0 以降用のファイル(34.4GB、NVFP4)も出しているので、同じ Basalt、同じ起動設定で比べます。
配布元は、16GB の GPU では試していないと書いています。

SHA-256: `ec2c253bf85aef43c616d3530462218e66252181dd51268235d71752e7bb7b79`

## 測り方

- 同じ問題を、同じ乱数の種、同じ起動設定で解かせます。違うのはモデルのファイルだけです。
- 問題の組を2つ使い、2組目はモデルの順番を逆にします。GPU の温度などの影響が片方に偏らないようにするためです。
- 思考の深さは、普段使う `low` と、両方の配布元が基準にする `xhigh` の2つです。
- サーバーの起動と停止は道具が行います。GPU のメモリーが使われていると始めません。普段の LLM サーバーは、先に自分で止めます。

```bash
export SPEED_BASALT=/path/to/basalt
export SPEED_PACK=/path/to/Swift-Qwen4-35B-A3B-NVFP4.basalt
export SPEED_PACK_CAP=/path/to/ThinkingCap-Qwen4-35B-A3B-NVFP4.basalt

scripts/thinking/models.sh check
scripts/thinking/models.sh run --out var/runs/models/run1 \
  --per-category 10 --public gsm8k=15 --public math500=15 --public code=15 --minutes 90
scripts/thinking/models.sh report --out var/runs/models/run1
scripts/thinking/models.sh export --out var/runs/models/run1 --effort low --study results/YYYYMMDD-models-low
```

ツール呼び出し、コードの書き換え、長い文脈は、速度の道具に同じ設定ファイルを渡して測ります。

```bash
SPEED_CONFIG=configs/experiments/speculation/models.toml \
  scripts/speculation/compare.sh run --out var/speculation/models1 --rounds 2 --minutes 45
```

## 採用の目安

`low` で「速い」と判定され、正答率の95%範囲が大きく下がっていなければ、実際の開発カードで確かめる段階に進みます。
短い問題だけの結果で、普段のモデルは替えません。
