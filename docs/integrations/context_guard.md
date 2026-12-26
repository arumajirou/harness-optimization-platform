# context_guard

シェル出力のうち、決まった種類だけを短くしてからモデルへ渡す。原文は手元に保存し、短くした出力の末尾に `[full output: <パス>]` を付ける。

## 対象

| 出力 | 扱い |
|---|---|
| pytest の出力 | `rtk log` の要約に、失敗、例外、位置、件数の行を加える |
| `git log`（`--stat` を含む） | コミット ID と件名だけにする |
| 時刻やレベルで始まるログ | `rtk log` の要約に、ERROR 以上、例外、位置、`TASK-123` 形式の ID を含む行を加える |
| ソース、diff、一覧、1000 バイト未満の出力 | 変えない |
| 保存した原文の読み直し | 変えない（コマンドに保存先のパスが含まれる場合） |

`rtk` がない、保存できない、時間切れ、短くならない、のいずれでも元の出力のまま渡す。

## 有効化

`python3`（3.12 以上）と `rtk` が PATH に必要。`R` はこのリポジトリの絶対パス。

OpenCode 2.x:

```bash
mkdir -p ~/.config/opencode/plugin
ln -s "$R/src/optimizer_platform/integrations/harnesses/opencode_context_guard/plugin.js" ~/.config/opencode/plugin/context_guard.js
```

Hermes:

```bash
mkdir -p ~/.hermes/plugins
ln -s "$R/src/optimizer_platform/integrations/harnesses/hermes_context_guard" ~/.hermes/plugins/
```

続けて `~/.hermes/config.yaml` の `plugins.enabled` に `hermes_context_guard` を加える。

どちらもコピーではなくリンクにする。プラグインは自分の実パスから `src` を探す。
手順は、隔離した設定フォルダと偽モデルで確認した。普段の設定フォルダでは試していない。

## 無効化

上で作ったリンクを消す。Hermes は `plugins.enabled` からも外す。

## 原文の保存先

`CONTEXT_GUARD_STORE` で指定する。なければ `$XDG_STATE_HOME/optimizer-platform/context-guard`、`XDG_STATE_HOME` もなければ `~/.local/state/optimizer-platform/context-guard`。

- 原文は秘密情報を含みうる。Hermes が秘密情報を伏せるのはプラグインの後なので、保存した原文は伏せられていない。
- フォルダは 0700、ファイルは 0600 で作る。すでにあるフォルダの権限は変えない。
- 自動では削除しない。不要になったら手で消す。

## 制限と未検証の点

- OpenCode が長さのために切り詰めた出力は、全文への案内を残すため変えない。
- Hermes が切り詰めた出力では、保存されるのも `[full output: ...]` が指すのも切り詰め後の内容。全文は、結果に付く `full_output_path` にある。
- WARN だけの行は、残るとは限らない。
- 実モデルでのタスク成功率は未検証。確認したのは、偽モデルに届いた内容だけ。
