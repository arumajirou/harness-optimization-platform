# Harness Optimization Platform

品質を維持してコストを削減する、ハーネス・LLM統合自動最適化プラットフォームの設計資料です。現在は資料とディレクトリ骨格のみで、実装はまだありません。

ローカルLLMと外部APIを混在させ、ソフトウェア開発タスクで評価します。モデル、思考予算、プロンプト、再試行、ツール、コンテキスト、ハーネス構成を探索し、品質ゲートを通過した候補を自動適用します。

## 資料の読む順番

1. [確定事項](docs/requirements/DECISIONS.md)
2. [要件・受入条件](docs/requirements/REQUIREMENTS.md)
3. [DDD](docs/architecture/DDD.md)
4. [MDD：モデル駆動開発](docs/architecture/MDD.md)
5. [ディレクトリ構造](docs/architecture/DIRECTORY_STRUCTURE.md)
6. [TDD](docs/implementation/TDD.md)
7. [実装手順](docs/implementation/IMPLEMENTATION.md)
8. [ローカルLLMへの指示](docs/implementation/LOCAL_LLM_PROMPT.md)
9. [OSS比較調査](docs/research/OSS_SURVEY.md)

## 実装の入口

既存OSSと本リポジトリを組み合わせる全体構成は[統合プラットフォーム設計](docs/architecture/INTEGRATED_PLATFORM.md)を参照してください。複数OSSの責務・費用・候補管理をControl Planeで統一します。

一括実装時は[実行・完了ポリシー](docs/implementation/EXECUTION_POLICY.md)、テスト停止時は[シェル性能診断](docs/operations/SHELL_PERFORMANCE.md)を使用してください。実装の宣言やセッション正常終了だけを完了判定にしません。

GitHub Issues・Projects・Actions・Rulesetsを使う実装手順は[GitHub実装運用ガイド](docs/operations/GITHUB_IMPLEMENTATION_GUIDE.md)を参照してください。設定候補と導入順を説明しており、設定済みという意味ではありません。

ローカルLLMへAGENTS.mdと上記資料を渡し、fake backendのE2Eから実装してください。Harness²、GEPA、DART、Optuna等はアダプター接続の候補で、統合済みではありません。

src/optimizer_platform/modulesは業務境界、integrationsは外部OSS、infrastructureは保存先、interfacesはCLI/API、bootstrapは組み立てを担当します。varは実行時に作成しGit管理しません。

公開ライセンスは未選択です。第三者OSSのライセンスと、このプロジェクト自体のライセンスは別途管理します。
