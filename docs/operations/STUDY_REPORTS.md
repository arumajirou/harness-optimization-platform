# 測定結果の置き場所と HTML レポート

測定の結果は `results/` に置き、そこから、はじめて見る人にもわかる HTML を作る。
このリポジトリは公開なので、数字と短い説明だけを置く。AI の返答の本文や、PC の中の場所は置かない。

## 使い方

```bash
export PYTHONPATH=src
python -m optimizer_platform.interfaces.cli.study check results    # 形と、個人情報がないことを確かめる
python -m optimizer_platform.interfaces.cli.study report results   # 各 report.html と index.html を作る
```

`index.html` がほかの PR とぶつかったら、main を取り込んでから `report` をもう一度実行し、作り直したものをコミットする。
HTML は1つのファイルで開ける。サーバーもインターネットも要らない。明るい画面と暗い画面の両方に対応する。

思考方式の測定(`scripts/thinking/compare.sh run`)の記録は、次のコマンドで公開用に変える。

```bash
scripts/thinking/compare.sh export --out var/runs/thinking/RUN --study results/20261229-NAME --title "題名"
```

## 置き場所

```text
results/
├── index.html                 # 一覧(自動)
└── YYYYMMDD-NAME/
    ├── study.json             # 何を調べたか
    ├── trials.jsonl           # 1行に1回の結果
    └── report.html            # レポート(自動)
```

新しい道具は、`src/optimizer_platform/integrations/<題名>/` に本体、`configs/experiments/<題名>/` に設定、
`scripts/<題名>/` に起動用のスクリプト、`tests/unit/integrations/<題名>/` にテストを置く。

## study.json

| 項目 | 必須 | 内容 |
| --- | --- | --- |
| `id` | はい | フォルダーと同じ名前 |
| `title`、`date`、`question` | はい | 題名、日付、何を知りたいか |
| `baseline` | はい | 比べるもとになる方式の id |
| `variants` | はい | 方式の id と、`title`、`description`(専門用語を使わない1文) |
| `groups` | はい | 問題の種類の id と、`title`、`description` |
| `limits` | はい | この結果から言えないこと |
| `headline`、`summary` | いいえ | 結論。`headline` がなければ、数字から言える範囲で自動で書く |
| `steps` | いいえ | 測り方の図の中身(`title`、`description`)。なければ共通の4手順 |
| `environment` | いいえ | モデル名などの条件 |
| `left_out` | いいえ | サーバーのエラーで除いた回数 |

## trials.jsonl

1行に1回。`problem`、`group`、`variant`、`repeat`、`score`(0から1)、`seconds` は必須、
`think_tokens`、`output_tokens` は任意。これ以外の項目があると、読み込みを止める。
`problem` には問題の id だけを書き、問題文は書かない。

## 判定のしかた

- 基準と同じ問題を解いた分だけを比べる。同じ問題の繰り返しは、先に平均する。
- 95%範囲は、問題を単位に2,000回取り直して計算する。範囲が0(時間は1倍)をまたげば「差は不明」と書く。
- 20問より少なければ、判定を書かない。
- `check` が見つけられるのは、よくある形のパス、メールアドレス、鍵だけ。説明文は、公開前に人の目でも読む。
