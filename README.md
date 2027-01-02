# Harness Optimization Platform

品質を維持してコストを削減する、ハーネス・LLM統合自動最適化プラットフォームです。共通 port、不変候補、SQLite 永続化、paired 非劣性ゲート、予算 accounting、復旧、rollback、CLI に加え、allowlisted local sandbox、独立 verifier、loopback OpenAI-compatible model backend、Optuna/Opikのfixed-version offline adapterを含みます。

ローカルLLMと外部APIを混在させる統合を目指しますが、本作業では paid external call、モデル download、GPU 利用、live trainingは行いません。Optunaは実Ask/Tell adapterとmock HTTP E2E、Opikはfixed SDKのloopback offline contractを検証済みです。Harness²・Strands Evals・AutoHarness・Airbnb AHO・Cisco FAPO・Agent Lightningは公式契約を記録した候補で、実接続完了ではありません。品質ゲートを通過した候補だけを CAS で適用します。

## fake MVP の再現

```bash
# 一時 SQLite を使う再現例（外部サービス不要）
PYTHONPATH=src python3 examples/fake_experiment/run.py

# CLI の全シナリオを新規の一時 DB で実行
DB="$(mktemp /mnt/e/huggingface/tmp/opencode/optimizer-demo.XXXXXX)"
PYTHONPATH=src python3 -m optimizer_platform.interfaces.cli.main --db "$DB" fake-demo

# 単体・統合・fake E2E
PYTHONPATH=src python3 -m pytest tests -q

# 実行可能なlocal/mock E2E（optional fixed-version environment）
PYTHONPATH=src /mnt/e/huggingface/tmp/opencode/optuna-venv/bin/python examples/executable_experiment/run.py
```

昇格は paired task outcomes と費用の両方を満たす場合だけです。不明費用や証拠不足は `INCONCLUSIVE` になり、failed/uncertain の実行を PASS に換算しません。詳しい検証手順と残存制限は [VALIDATION.md](docs/implementation/VALIDATION.md) を参照してください。

## 測定結果のレポート

`results/` の記録から、図、グラフ、表、解説つきの HTML を作ります。

```bash
PYTHONPATH=src python3 -m optimizer_platform.interfaces.cli.study report results
```

使い方と記録の形は [STUDY_REPORTS.md](docs/operations/STUDY_REPORTS.md)、AI の考え方を比べる道具は [THINKING_MODES.md](docs/operations/THINKING_MODES.md) を参照してください。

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
10. [開発検証ランナー（lint・型検査・成果物・ロック）](docs/implementation/DEV_VERIFY.md)

## 実装の入口

[追加実装計画](docs/implementation/FOLLOWUP_PLAN.md) に、探索再開・受入証拠・OSS統合・運用検証の設計とテスト仕様をまとめています。[実装用プロンプト](docs/implementation/FOLLOWUP_PROMPT.md) はF01から開始できます。

全OSS統合と実運用準備の完了条件は[最終受入基準](docs/implementation/FINAL_ACCEPTANCE.md)を参照してください。未検証・skip・資源待ちは完了として数えません。

実装要件の詳細: [ハーネス最適化16要素](docs/architecture/HARNESS_OPTIMIZATION.md)、[7つのOSSの接続計画](docs/integrations/OSS_IMPLEMENTATION_PLAN.md)、[統合契約のTDD](docs/implementation/TDD.md)。候補選定・設計・実接続検証の状態を区別してください。

既存OSSと本リポジトリを組み合わせる全体構成は[統合プラットフォーム設計](docs/architecture/INTEGRATED_PLATFORM.md)を参照してください。複数OSSの責務・費用・候補管理をControl Planeで統一します。

一括実装時は[実行・完了ポリシー](docs/implementation/EXECUTION_POLICY.md)、テスト停止時は[シェル性能診断](docs/operations/SHELL_PERFORMANCE.md)を使用してください。実装の宣言やセッション正常終了だけを完了判定にしません。

GitHub Issues・Projects・Actions・Rulesetsを使う実装手順は[GitHub実装運用ガイド](docs/operations/GITHUB_IMPLEMENTATION_GUIDE.md)を参照してください。設定候補と導入順を説明しており、設定済みという意味ではありません。

ローカルLLMへAGENTS.mdと上記資料を渡し、fake backendと実行可能なlocal/mock E2Eから実装してください。OptunaとOpikはfixed-version offline検証済みです。Harness²、GEPA、DART、Strands Evals、AutoHarness、Airbnb AHO、Cisco FAPO、Agent Lightning等はアダプター接続の候補で、統合済みではありません。詳細なR/H/A/OSS evidence matrixは [COMPLETION_MATRIX.md](docs/implementation/COMPLETION_MATRIX.md) を参照してください。

src/optimizer_platform/modulesは業務境界、integrationsは外部OSS、infrastructureは保存先、interfacesはCLI/API、bootstrapは組み立てを担当します。varは実行時に作成しGit管理しません。

公開ライセンスは未選択です。第三者OSSのライセンスと、このプロジェクト自体のライセンスは別途管理します。
