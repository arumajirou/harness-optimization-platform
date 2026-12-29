# LoRA アダプターの台帳、検査、選択

Swift-Qwen4、Muse Glimmer 1.5、Mistral 5 Nano に付けるアダプターを、モデルを動かさずに調べる道具です。
アダプターは、本体の重みを変えずに横に添える小さな差分です。

```
scripts/adapters/adapters.sh list                                  # 台帳と判定
scripts/adapters/adapters.sh check MODEL FILE...                   # ファイルの検査(GPU 不要)
scripts/adapters/adapters.sh downloads --have FILE...              # 足りないものと合計サイズ(取得はしない)
scripts/adapters/adapters.sh choose --profiles P --trials T --task-class code   # 設定を1つ選ぶ
```

`MODEL` は `qwen4-35b-a3b`、`muse-glimmer-1.5-30b`、`mistral-5-nano` です。
`check` の終了コードは、すべて合格なら 0、1つでも不合格なら 1、使い方の誤りなら 2 です。

## 台帳

`configs/experiments/adapters/catalog.toml` に、出どころ、大きさ、判定とその理由があります。
Mistral 5 Nano の公開名は `NemoChonk-Nano-95B-A7B-Preview` です。「Mistral 5 Nano」で探しても、アダプターは見つかりません。

## 検査でわかること、わからないこと

`check` は、Basalt 0.12.0 の読み込み規則(名前、幅、rank、設定)をヘッダーに当てはめ、NaN、無限大、全部ゼロの重みと、同じ内容のファイルを探します。

- 合格は「形が合う」という意味です。実機での読み込みは、Basalt の `tools/adapter_check.py` で別に確かめます。
- `adapter_check.py` の合格は「混ぜて動かしても結果が変わらない」という意味です。性能が上がったという意味ではありません。
- 規則は Basalt の版ごとに変わります。版を上げたら `basalt.py` を見直してください。

## 選択の規則

返すのは `model_id, adapter_id, adapter_scale, reasoning_effort, reasoning_budget, engine_profile, fallback_profile` です。

1. 実機で確認済みで、文脈の長さ、ツール、言語、空き VRAM が合い、その課題で失敗していない設定だけを候補にします。
2. 普段の設定(`profiles.toml` の先頭)が基準です。同じ問題を60問以上測り、正答が確かに多いか、正答が同程度で時間が 0.9 倍未満のときだけ替えます。
3. 候補が多いほど、合格の線を厳しくします。同じ問題を seed を変えて繰り返しても、問題数は増えません。
4. 選ぶときは `split = "search"` の記録だけを使います。`final` は最後の報告用です。同じ問題が両方にあると止まります。

電力は記録できますが、選択にはまだ使いません。`reasoning_effort` を書かない設定では、思考の深さを既存のプラグインに任せます。
推論の方法(Python を使うかなど)の選択は、ここでは扱いません。

`choose.advance` は、段階的に候補を減らすときに使います。最後の枠で同点なら、同点の候補を全部残します。
名前の順では選びません。全員が同点なら「順位なし」と返すので、もっと難しい問題が必要です。
