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

ローカルLLMへAGENTS.mdと上記資料を渡し、fake backendのE2Eから実装してください。Harness²、GEPA、DART、Optuna等はアダプター接続の候補で、統合済みではありません。

src/optimizer_platform/modulesは業務境界、integrationsは外部OSS、infrastructureは保存先、interfacesはCLI/API、bootstrapは組み立てを担当します。varは実行時に作成しGit管理しません。

公開ライセンスは未選択です。第三者OSSのライセンスと、このプロジェクト自体のライセンスは別途管理します。
