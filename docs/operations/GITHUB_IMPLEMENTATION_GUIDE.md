# GitHubを使う実装・運用ガイド

調査日: 2026-12-26。対象: arumajirou/harness-optimization-platform。
この文書は推奨設定と利用手順。リポジトリ設定やActionsが設定済みであることを意味しない。料金、利用枠、機能の可否は実際のアカウント設定で確認する。

## 最初に使う機能

| GitHub機能 | 本プロジェクトでの用途 | 導入時期 |
|---|---|---|
| Issues / Issue Forms | 実装スライス、受入条件、再現手順を定型化 | 直ちに |
| Sub-issues / dependencies | Epicを分解し、実装順とblockedを表示 | 直ちに |
| Projects | Ready、作業中、検証待ち、Doneを可視化 | Issue整備後 |
| Milestones | fake MVP、hybrid、最適化、自動適用の節目 | 直ちに |
| Branch / Draft PR | ローカルLLMの変更単位とレビュー入口 | 実装開始時 |
| Actions / Checks | 単体・契約・fake E2Eを自動検証 | 最初の実装PR |
| Rulesets | mainへのPRとチェック成功を要求 | CI成功後 |
| CODEOWNERS | domain、gate、registry等の確認担当 | レビュー担当確定後 |
| Dependabot | Python依存とActionsの更新PR | lockfileとCI導入後 |
| Code scanning / secret scanning | 公開コードの問題を検出 | Python実装開始後 |
| Releases / Tags | 再現可能な資料版・実装版 | 節目ごと |
| Artifacts / Job summary | テスト結果、比較結果、実行証跡 | CI開始後 |
| Environments | benchmarkや運用適用を実行する環境の分離 | 実測開始時 |
| Discussions / ADR | 研究の相談と確定設計判断 | 必要に応じて |

## Issueと実装順

親Issueを「fake MVP」とし、次をsub-issueにする。各IssueにはRxx要件、変更するcontext、Given/When/Then、対象テスト、完了条件を記載する。

1. モデル・hash・不変条件（TDD 1–3）
2. SQLite・予算予約・再開（TDD 4/10/11）
3. 品質gate・registry・rollback（TDD 5–9）
4. fake CLI・評価データ分離（TDD 12–14）
5. OpenAI互換・Docker契約
6. Optuna ask/tell
7. Harness² / GEPA / DARTの個別検証

2は1に依存、3は1と2に依存、4は3に依存する。5以降はfake E2E完成を前提にする。依存は本文への記載だけでなくGitHubのBlocked byでも登録する。

ラベル案: type:feature、type:bug、type:research、type:docs、area:domain、area:harness、area:evaluation、area:registry、area:integration、needs-evidence。単なるラベル追加で自動化されるわけではなく、Projectsやワークフローの条件に利用する。

## Projectsの構成

Status: Backlog → Ready → In progress → In review → Done。別フィールドとしてPhase、Context、Priority、Evidenceを設ける。実装着手条件は受入条件が明確、依存が解消、作業対象が一つのスライスであること。

ビューは「Phase別ロードマップ」「Context別ボード」「Blocked一覧」「研究候補」に分ける。DoneはPRマージだけでなく、Issueの受入条件と実測証跡が揃ったことを確認する。Projectsの自動追加・状態更新はUIで設定し、権限が不足する場合はIssueとMilestoneだけでも進行できる。

## ローカルLLMの作業手順

以下は利用例。実際のIssue番号に置き換える。gh認証とgitの認証は利用者側で設定する。

```bash
rtk gh issue view 12 --repo arumajirou/harness-optimization-platform
rtk git switch -c feat/12-budget-reservation
# AGENTS.mdと関連仕様を読み、失敗するテスト→実装→整理
rtk proxy uv run pytest tests/unit/modules/experiments
rtk git diff --check
rtk git add src tests
rtk git commit -m "feat: reserve experiment budget atomically"
rtk git push -u origin feat/12-budget-reservation
rtk gh pr create --draft --title "feat: atomic budget reservation" --body-file /tmp/pr-body.md
rtk gh pr checks
```

PR本文にはCloses #12、変更理由、受入条件、失敗テストの確認、成功テストの実測結果、残る制限を書く。LLMにmainへ直接pushさせず、作業ブランチとPRで差分を残す。マージにはCI成功と変更内容の確認を使う。

## Actionsの設計

初期は外部APIやGPUを必要としない検証をpull_requestで実行する。推奨ジョブ名はdocs、unit、contract、fake-e2e。Python実装後にlint/typecheckを追加する。未実装の段階で空のpytest実行を成功扱いにするワークフローは置かない。

チェック内容: 文書相対リンク、Ruff、mypy、pytest、依存方向検査、候補hashと評価hashの一致、同時昇格、予算上限、再開、rollback。TDDのRedをCIへコミットする必要はなく、PRにRed→Greenの証跡を残し、最終コミットの全必須チェックをGreenにする。

既定permissionsはcontents: read。Actionsは公式リポジトリの完全commit SHAに固定し、実装時にSHAを確認する。concurrencyで同一PRの古い実行を停止し、timeoutを設定する。ArtifactsにはredactしたJUnit、集計metrics、設定hash、commit SHAを保存し、秘密情報・隠しテスト・生の機密トレースを含めない。

有料APIとローカルGPU測定はworkflow_dispatchまたは認証されたローカルCLIで明示実行する。GPU runnerを公開PRの任意コードへ開放しない。self-hosted runnerを使う場合、信頼済みrevisionに限定した隔離実行と後片付けを設計する。

## mainの保護

Settings → Rules → Rulesetsでmain対象のルールを作る。PR経由、force push禁止、削除制限、CI必須を設定する。必須status名は一度実行して成功した実名を選ぶ。存在しないジョブを必須化するとマージできなくなる。

個人開発では自分のPRへ自分で承認レビューできないため、必須承認人数を無条件に1へ設定しない。別レビュアーがいる場合にCODEOWNERSとレビュー必須を有効化する。自動適用される最適化ポリシーと、GitHubのソースコードのマージは別のライフサイクル。

## 依存・リリース・公開資料

Dependabotはuv.lock等の実際の管理方式に合わせる。Actions更新も対象にし、更新PRを同じ契約テストで検証する。catalog/dependencies.yamlに研究候補の固定版とOSS licenseを記録する作業は、依存更新とは別に必要。

リリースは当初docs-v0.1等の資料版、実装後v0.1.0等へ区別する。Release notesに実装済み能力、確認した環境、評価条件、未検証の連携を記載する。大きなモデル・dataset・実行出力はGitへ追加せず、必要に応じArtifactや別ストレージで保持する。

## 導入順

1. Issue Form、PR template、CONTRIBUTING、ラベル、Milestoneを用意する。
2. fake MVPのIssueと依存を登録し、Projectsへ追加する。
3. 最初の実装PRで実際に動くCIを導入する。
4. 成功したCIをRulesetsの必須チェックへ設定する。
5. hybrid検証時にSecrets、Environments、実測ワークフローを追加する。
6. Harness²等は研究Issueで接続契約を確認し、成功したものだけ実装Issueへ移す。

## 公式資料

- [Issue Forms](https://docs.github.com/en/communities/using-templates-to-encourage-useful-issues-and-pull-requests/syntax-for-issue-forms)
- [Sub-issues](https://docs.github.com/en/issues/tracking-your-work-with-issues/using-issues/adding-sub-issues)
- [Issue dependencies](https://docs.github.com/en/issues/tracking-your-work-with-issues/using-issues/creating-issue-dependencies)
- [Projects](https://docs.github.com/en/issues/planning-and-tracking-with-projects/learning-about-projects/about-projects)
- [Rulesets](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/about-rulesets)
- [Required status checks](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets)
- [Actions secure use](https://docs.github.com/en/actions/reference/security/secure-use)
- [Environments](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments)
- [Dependabot](https://docs.github.com/en/code-security/dependabot/working-with-dependabot/dependabot-options-reference)
