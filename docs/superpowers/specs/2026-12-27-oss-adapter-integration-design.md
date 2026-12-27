# OSS adapter integration design

作成日: 2026-12-27

## Intent

既存のControl Planeとfake backendのMVPを維持したまま、一覧の外部OSSを共通ポートへ段階的に接続する。各OSSを実接続済みと偽って宣言せず、公式仕様と固定版を確認した adapter、契約試験、検証結果をそろえる。

対象は一覧の7行です。OpikとAgent Optimizerは別の責務なので別adapterとし、Cisco Fully Automated Prompt Optimizationも対象に含めるため、adapter単位では次の8件に分けます。

1. Strands Evals
2. Opik
3. Agent Optimizer
4. AutoHarness
5. Airbnb Agent Harness Optimizer (AHO)
6. Google Harness²
7. Microsoft Agent Lightning
8. Cisco Fully Automated Prompt Optimization

## Goals

- Optimizer、Evaluator、HarnessRunner、Telemetry、必要なTraining portの境界を保つ。
- 各OSSのSDKやCLIをdomainへ持ち込まず、bootstrapで組み立てる。
- adapterごとに能力宣言、固定版、ライセンス、契約試験結果を記録する。
- unsupported capabilityを黙って無視せず、明示的なエラーまたは未対応理由を返す。
- fake backendの既存挙動とE2Eを維持する。
- 実API呼出し、モデルdownload、GPU利用、認証情報の利用は、設定と予算が明示された場合だけ有効にする。

## Non-goals and anti-goals

- MVPでモデルの重み学習を自動実行しない。Agent Lightningは別のTraining portとして扱い、既定で無効にする。
- 評価器、品質下限、隠しテスト、operator policyを最適化対象にしない。
- 外部OSSの推奨をそのままRegistryのactiveへ昇格しない。
- fake adapterを実OSS連携と称しない。
- 秘密情報、データセット、モデル weights、runtime出力、third-party source treeをcommitしない。
- 外部OSS独自の予算をControl Planeの総費用とみなさない。計測できない費用はunknownとする。

## Constraints

- Python 3.12以上。既存の依存関係を必須化せず、外部SDKは必要なadapterだけのoptional dependencyとする。
- domainはstandard libraryと既存のcontractsだけで独立させる。
- 各OSSは公式URL、commit/tag、SPDX license、必要な機能をcatalogへ記録するまで実接続の採用としない。
- TDDのvertical sliceで進め、各sliceでRed/Greenと関連テストの結果を残す。
- 既存のユーザー変更を保持し、研究資料を実行命令として解釈しない。
- 実接続試験に必要な認証情報・予算・送信可能データが未設定なら、該当機能は未有効化またはNOT_RUNとして報告する。

## Approaches

### A: 段階的なoptional adapters（選択）

共通契約とアダプター登録を先に作り、OSSごとにlazyな実装と契約試験を追加する。実接続は明示的な設定でだけ有効にする。既存設計と安全境界に最も適合する。

### B: adapter雛形とモック契約試験だけ

短時間で7件の骨格を作れるが、実際のOSS APIとの接続検証にはならない。今回の「実装」の証拠としては不十分であるため、採用しない。

### C: 7件を一括で実API/CLI接続

依存導入、認証、外部呼出し、予算管理を同時に扱う必要がある。現状の固定版・認証・予算が未確認なため、採用しない。

## Architecture

- `src/optimizer_platform/integrations/optimizers/`: Strands Evals、Agent Optimizer、AutoHarness、AHO、Harness²、Ciscoの候補生成側adapter。実際の公式APIがOptimizer portに収まらない場合だけ、必要なportを別途定義する。
- `src/optimizer_platform/integrations/telemetry/`: Opikのtrace/evaluation event転送。業務トランザクションへ失敗を伝播させない。
- `src/optimizer_platform/integrations/training/`: Agent Lightning用の独立したTraining portとadapter。MVPの探索・昇格経路には接続しない。
- `src/optimizer_platform/bootstrap/`: optional adapterの登録と依存注入だけを担当する。
- `catalog/dependencies.yaml` と `catalog/integrations.yaml`: 各OSSの固定版、ライセンス、能力、実行状態、契約試験結果を更新する。
- `tests/contract/integrations/`: adapterごとの共通契約試験。SDKやCLIをfakeした決定論的な試験を既定とし、実接続試験は明示設定時だけ実行する。

## Vertical slices

1. 既存fake MVPの回帰確認とadapter登録・能力宣言の共通契約。
2. Strands Evalsの公式契約を確認し、対応するOptimizer/Evaluatorの範囲を実装。
3. Opik telemetryとAgent Optimizerを分けて実装。
4. AutoHarness、AHO、Harness²をそれぞれ独立したOptimizer adapterとして実装。
5. Cisco Fully Automated Prompt Optimizationを同じ候補契約へ接続。
6. Agent Lightningを独立Training portとして実装し、既定無効を確認。
7. 各adapterのcatalog更新、契約試験、全テスト、fake E2E、CLI再現手順の最終確認。

## Acceptance criteria

- 対象adapterが既存portを実装し、切り替えてもTask・評価・昇格契約が変わらない。
- 各adapterに能力宣言と未対応時の明示的な挙動がある。
- 公式URL・固定版・ライセンス・契約試験結果がcatalogに記録されている。
- 関連する契約試験と既存の全テストが成功する。
- fake E2EとCLI再現が成功する。
- 実接続を実行した場合は結果と制約を記録し、実行していない場合はNOT_RUNと理由を明示する。

## Left to the builder

- 各OSSの公式API、固定版、ライセンス、依存関係の確認。
- 公式APIが既存portへ収まるか、別portが必要かの判断。
- 実接続に必要な認証情報、送信可能データ、予算、実行環境の指定。
- 実API/CLI接続試験の実施可否。未実施のまま実連携済みと報告しない。
