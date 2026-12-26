# GitHubプロジェクト管理の段階導入設計

日付: 2026-12-26  
対象リポジトリ: `arumajirou/harness-optimization-platform`  
対象ブランチ: `main`（現在 `a454a5f`）

## 意図

実装タスク、レビュー、自動検証、ブランチ保護をGitHub上で一続きに管理する。Issueを受入条件の起点とし、Projectsで作業状態を可視化し、PRで変更をレビューし、Actionsで実測した検証結果を残す。CIが実際に成功した後にのみRulesetsで必須チェックを設定する。

## 現状の事実

- ローカルの `main`、`origin/main`、`refactor/unified-architecture` は同じ `a454a5f` で、作業ツリーは clean。
- GitHub側のIssuesとPRは空で、`.github` ディレクトリも存在しない。リポジトリはPublicである。
- 現在利用できるGitHub MCPは読み取り専用で、Projects、Rulesets、Actionsの作成・設定を直接実行できない。
- GitHub Freeの個人アカウントでは、公開リポジトリにIssues、Projects、Actions、Rulesetsを利用できる。標準のGitHub-hosted runnerは公開リポジトリで無料。
- `pyproject.toml` はPython 3.12以上、開発依存はpytest以上である。外部APIやGPUは初期CIに必要ない。

## ゴール

1. Issueにタスク、受入条件、証拠へのリンクを残す。
2. Projectsに Backlog / Ready / In progress / In review / Done の状態を設ける。
3. PRに変更理由、受入条件、Red/Green、テスト、fake E2E/CLI、残存制限を記録する。
4. pull_requestで全テストを実行するActionsを用意する。
5. CI成功後に、PR経由・force push禁止・削除禁止・必須status checkをRulesetsで設定できる状態にする。

## 非ゴール

- 外部API、モデルdownload、GPU実行、有料APIの自動実行。
- mainへの直接push、PRなしmerge、自動merge。
- evaluator、品質下限、隠しテスト、運営者ポリシーの最適化。
- secret、dataset、model weight、runtime outputのGitへの追加。
- CIがまだ成功していない段階での必須check設定。

## 比較した方式

1. **段階導入（採用）**: Issue/PRテンプレートとCIを準備し、Projectsを整備し、CI成功後にRulesetsを設定する。失敗や権限不足を後続設定へ波及させない。
2. **一括設定**: 5機能を同時に設定する。早いが、必須checkの名前や権限を未検証のまま固定するリスクがある。
3. **UI手順のみ**: リモート変更を行わない。確認しやすいが、ファイルとGitHub設定の整合を後で取る必要がある。

## 設計内容

初期構成は **GitHubのみ** を推奨する。新たなOSSを追加するのは、Gantt、予算、時間管理、完全なオンプレミス管理などの明確な要件が生まれた場合に限る。

### 1. Issues

- 親Issueを「fake MVPの残作業」とし、実際に未完了のスライスだけをsub-issueにする。既に検証済みの作業を未完了として再起票しない。
- 各Issueには目的、受入条件、変更対象context、Given/When/Then、対象テスト、完了証拠を記載する。
- 依存関係はGitHubのBlocked byで登録し、本文だけに依存を書かない。
- ラベルは `type:feature`、`type:bug`、`type:research`、`type:docs`、`needs-evidence` から始める。areaラベルは実際のcontextが確定してから追加する。

### 2. Projects

- Status: Backlog → Ready → In progress → In review → Done。
- 別フィールドに Phase、Context、Priority、Evidence を設ける。
- Readyの条件は受入条件が明確、依存が解消、作業対象が一つのスライスであることとする。
- DoneはPR mergeだけでなく、Issueの受入条件と実測証拠がそろったことを確認して移動する。
- 個人アカウント配下のリポジトリなので、User Projectを優先する。Organizationを使う場合は別途判断する。現状は未作成。

### 3. PRレビュー

- `.github/PULL_REQUEST_TEMPLATE.md` に、Issueリンク、変更理由、受入条件、Red/Green、テストコマンドと結果、fake E2E/CLI、残存制限を設ける。
- 初期はdraft PRから開始し、CIと変更内容の確認後にmergeする。
- 個人リポジトリでは自分への承認を必須にせず、別レビュアーがいる場合だけレビュー必須を検討する。

### 4. Actions

- `.github/workflows/ci.yml` を pull_request トリガーで追加する。
- Python 3.12で開発依存をインストールし、`PYTHONPATH=src python3 -m pytest tests -o addopts='' -q` を実行する。
- 外部API、GPU、secretを必要としない。空のテストディレクトリを成功扱いにしない。
- 最初のジョブ名と必須status nameは、実際にCIを実行して成功した結果から確定する。

### 5. Rulesets

- CI成功後に `main` に対してPR経由、force push禁止、削除禁止、実際に成功したstatus checkを必須にする。
- 現状は未設定。読み取り専用MCPでは変更できず、GitHub UIまたは別途許可された認証済みAPIが必要。

## OSSツール調査（2026-12-26）

公式資料で確認した範囲の比較。最新トレンドを一つのランキングで断定せず、GitHubとの連携と自前ホストの運用負荷で評価する。

| ツール | 強み | GitHub連携・運用コスト | 本案件の評価 |
|---|---|---|---|
| GitHub（既存） | Issues、Projects、PR、Actions、Rulesetsを一か所で管理 | PublicならFreeの範囲で開始でき、新規サーバー不要 | **推奨** |
| Redmine 7.0.4 | 活発に保守される issue tracking、Gantt、plugin生態系 | 自前ホスト。GitHub PR連携やKanbanはplugin依存の可能性 | 既存環境や強固なオンプレミス要件がある場合のみ |
| OpenProject Community | 計画、Gantt、予算、時間管理などの包括的PM機能 | 公式のGitHub連携でcommit/PR/Actionsをwork packageへ連携。Communityは無料だがDocker/PostgreSQLとサーバー管理が必要。最小要件は4 CPU/4GB/20GB | 高度なPMが必要になった場合の第一候補 |
| Plane Community | モダンなUI、work item、cycles、docs | GitHub integrationは公式資料でProと明記。self-hostedの運用も必要 | 今回の低コスト要件には不適 |
| Taiga | Scrum/Kanbanに強い | Docker構成だがPostgreSQL/RabbitMQなどの複数サービスが必要 | 今回の小規模fake MVPには過剰 |
| Forgejo / Gitea | 軽量なself-hosted forge、issues、Actions | GitHubからの移行とrunner設定が必要。軽量でも運用責任は残る | GitHub既存のため導入メリットが小さい |
| GitLab | code、issues、CI/CDを統合 | self-hostedはリソース要件が大きく、GitHubからの移行も発生 | 今回は移行コストが大きい |

### 推奨構成

1. **今はGitHubのみでIssues・User Projects・PR・Actions・Rulesetsを整備する。** Publicリポジトリのため、追加のサブスクリプション費用をかけずに始められる。
2. Gantt、予算、時間管理、完全なオンプレミス運用が必要になったら **OpenProject Community + GitHub連携** を再評価する。Redmineは既存環境やpluginを活用したい場合に選択する。
3. PlaneのGitHub連携がProであること、Taiga/Forgejo/GitLabの移行・運用負荷を考慮し、現時点では新規追加しない。

### 参考資料

- GitHub pricing: https://github.com/pricing
- GitHub Projects: https://docs.github.com/en/issues/planning-and-tracking-with-projects/learning-about-projects/about-projects
- GitHub Rulesets: https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/about-rulesets
- GitHub Actions billing: https://docs.github.com/en/billing/concepts/product-billing/github-actions#included-compute-usage-and-storage
- Redmine download: https://www.redmine.org/projects/redmine/wiki/Download
- OpenProject GitHub integration: https://www.openproject.org/integrations/github/
- OpenProject system requirements: https://www.openproject.org/docs/installation-and-operations/system-requirements/
- Plane open source: https://plane.so/open-source
- Plane GitHub integration: https://docs.plane.so/integrations/github
- Forgejo: https://forgejo.org/
- Taiga production setup: https://docs.taiga.io/setup-production.html
- GitLab installation requirements: https://docs.gitlab.com/install/requirements/

## 未解決・制限

- GitHubの認証・権限、Projectsの作成先、Rulesetsの設定操作は未確認。
- 初期Issuesの内容は、現在の実装と検証結果を照合してから確定する。
- CIのジョブ名を事前にRulesetsへ固定しない。

## 検証方法

- 設計承認後、変更は小さなスライスに分け、各ファイルの差分を確認する。
- workflow追加後はYAMLの構文を確認し、全テストを実行して終了コードと件数を記録する。
- pull_requestでCIが実際に成功したことをGitHub側で確認してからRulesetsを検討する。
- リモート変更ができない場合は、成功と報告せず、必要なUI操作または許可された認証手順を残す。
