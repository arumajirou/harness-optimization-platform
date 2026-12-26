# コンテキスト圧縮候補の分離検証ハーネス設計

日付: 2026-12-26  
対象: `harness-optimization-platform`  
選択した方式: 分離検証ハーネスの実装（本番アダプターやglobal設定の変更は行わない）

## 意図

報告に挙げられた各リポジトリが、実際にコンテキストを削減できるかを、同一の小さなフィクスチャで検証する。バイト削減率だけを成功とみなさず、必須情報の保持、エラー情報の保持、元の出力への再検索を確認する。

## 現状の事実

- プロジェクトは fake backend MVPで、コンテキスト圧縮の本番アダプターは存在しない。
- 既存テストは `PYTHONPATH=src python3 -m pytest tests -o addopts='' -q` で **93 passed**。
- `catalog/dependencies.yaml` と `catalog/integrations.yaml` は未作成。接続検証時に公式URL、固定commit/tag、SPDXライセンス、検証日、契約試験結果、制約を記録する。
- 第三者リポジトリは `/mnt/e/huggingface/tmp/opencode/context-compression-audit-20261226/` へ shallow clone済み。プロジェクトへthird-party source treeをコミットしない。
- 現在のOpenCode global設定からはContext Modeの登録を削除済み。新規監査でもglobalフックを変更せず、直接CLIを実行するか、分離したHOME/XDGを使う。

## 確認済みの候補と注意点

| 候補 | Cloneしたcommit | 確認したライセンス・制約 |
|---|---|---|
| `rtk-ai/rtk` | `bfdbcec4153fbd69da7845c66802ebdac757c631` | ルートはApache-2.0。ただしdefault featuresに `rtk-engine`（BUSL-1.1）をリンクする。Apacheのみと断定しない |
| `headroomlabs-ai/headroom` | `43cfe556b3717d78876c742ef6a031c52b29ff55` | Apache-2.0。Python 3.11以上、依存が多い |
| `mksglu/context-mode` | `106312f99e1075497b35e962c95f485ec3b1ade1` | Elastic-2.0。Node >=24.15.0 |
| `thedotmack/claude-mem` | `f84429dbf537040e98ea6d906b67a925ec8e444c` | Apache-2.0。セッション記憶・圧縮で、ツール出力圧縮とは測定対象が異なる |
| `ranxianglei/billion-context` | `c0bd4372fac22a8b932b310a60d7ba04bb1e13b3` | MIT。README上、実モデル統合は今後の課題と明記 |
| `mstuart/tare` | `b4c82db001407c582f41e54c27ba8cf0ecc036ae` | MIT。報告の名称から特定した候補 |
| `Open330/context-compress` | `59fae35a7b383876a34f84090f6da978e230795a` | MIT。報告の名称から特定した候補 |
| `LeonLixyz/LCLM` | `45de65087d910c7d6e5e478e0930a716c34d4d10` | ルートにLICENSEファイルなし。モデル・GPU・外部データ/downloadが必要で、今回のdefault実行対象外 |

StarsやTrending順位は圧縮効果の証拠にしない。

## ゴール

1. 同一フィクスチャに対するbaselineとcandidateのバイト数を測定する。
2. 必須マーカー（Task ID、禁止事項、エラー行、スタックトレース）を候補出力から確認する。
3. candidateが原文保持・再検索を提供する場合だけ、その復元を検証する。
4. 実行終了コード、timeout、エラー、所要時間、commit、環境をJSON/Markdown証跡に記録する。
5. 実際に実行できた候補と、未実行・判定不能の候補を区別する。

## 非ゴール

- global OpenCode設定、provider、MCP、permission、既存pluginの変更。
- 本番アダプターの一括導入、自動昇格、品質ゲートの変更。
- 外部API呼び出し、モデルdownload、GPU実行、secretやdatasetのGit追加。
- バイト削減率だけで「同じ回答」「タスク成功率維持」と断定すること。
- third-party source tree、runtime output、secretをリポジトリへ保存すること。

## 比較した方式

1. **共通の分離検証ハーネス（選択）**: 純粋な測定ロジックとsubprocess runnerを実装し、各候補を個別adapterで呼ぶ。再現性と安全なrollbackが取りやすい。
2. **各OSS自身のbenchmarkだけを実行**: 各候補の主張を確認できるが、共通指標・必須情報保持・証跡の比較ができない。
3. **全候補の本番アダプターを一括実装**: 機能連携は広がるが、API・ライセンス・依存・セキュリティ確認が未了のため現段階では不適切。

## 設計内容

### 1. 純粋な測定ロジック

`src/optimizer_platform/integrations/context_compression/measurement.py` に置く。

- input/outputをbytesとして扱い、`reduction_percent`を計算する。
- baselineより小さいことだけをPASSにせず、exit statusと必須マーカーを同時に判定する。
- マーカーはexact byte matchで確認し、見つからないものを記録する。
- tokenizerを注入しない場合はtoken数を推定値として出さない。byte指標を主指標とする。
- timeout、nonzero exit、output cap超過は成功扱いにしない。

### 2. 分離されたsubprocess runner

`src/optimizer_platform/integrations/context_compression/runner.py` に置く。

- `shell=False`、明示的なargument list、timeout、stdout/stderrのcapを実装する。
- candidateごとに一時HOME/XDGディレクトリを使い、環境変数は必要最小限に制限する。
- networkやsecretを必要とするcommandはdefaultでは拒否し、明示的な実験設定でのみ許可する。
- raw outputは一時領域に保管し、再検索テストに使う。証跡にはsecretを書き込まない。

### 3. 薄いCLIと共通契約

`src/optimizer_platform/interfaces/cli/context_compression_audit.py` をthin entry pointとする。

- fake adapterによる端末再現を先に実装する。
- candidate定義は名称、公式URL、固定commit、command、timeout、must-keep markers、capabilityを宣言する。
- 未対応candidateは黙ってスキップせず、`NOT_RUN`/`INCONCLUSIVE`と理由を記録する。

### 4. catalogと検証文書

`catalog/dependencies.yaml`、`catalog/integrations.yaml`、`docs/integrations/context_compression.md` を追加する。各候補の固定commit、ライセンス、検証状態、既知の制約を記録する。

### 5. 証跡

`var/runs/<run_id>/` にJSONとMarkdownを保存する。runtime outputやsecretはGit管理しない。性能数値にはrun count、range、limiterを付ける。

## TDDと実装順

1. measurementの failing testを先に書き、Redを確認してから最小実装する。
2. runnerのtimeout、nonzero exit、output cap、環境分離のテストを追加する。
3. fake adapterでCLI E2Eを通し、JSONとMarkdownを検証する。
4. catalogと文書を固定commit単位で更新する。
5. 実候補は一つずつ、レビュー済みのinstall手順だけで分離環境で実行する。失敗や未実行は隠さず記録する。
6. 既存93テストと新規テストをすべて実行し、fake E2EとCLI再現手順を報告する。

## 受入条件

- 新規のunit/contract/integrationテストがRed→Greenで確認できた。
- fake E2Eでbaseline/candidate、削減率、must-keepの合否、終了コード、証跡パスを確認できる。
- 各候補は実測値、または具体的な未実行理由と次の操作を持つ。
- 既存テストと新規テストがすべて成功する。
- global設定と既存のunrelatedな変更（`docs/superpowers/`の既存ファイル）へ影響を与えない。

## 未解決事項

- 各候補のinstall/build手順と実際のCLI契約は、コードレビュー後に確定する。
- LCLMはライセンス、model checkpoint、GPU、外部datasetの確認が完了するまで未評価とする。
- 実モデル統合が未成熟なbillion-contextは、mock testsと実モデル結果を混同しない。
- 性能比較を主張する場合は、少なくとも5回の交互実行とrun-to-run spreadが必要。
