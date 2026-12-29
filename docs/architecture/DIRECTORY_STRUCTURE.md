# 管理・拡張しやすいプロジェクト構造

プロジェクト名は仮称Harness Optimization Platform、リポジトリ名はharness-optimization-platform、Python packageはoptimizer_platform。以下は実装時の設計であり、実装コードの作成や移動を示すものではない。

```text
harness-optimization-platform/
├── README.md
├── AGENTS.md
├── pyproject.toml
├── uv.lock
├── .github/workflows/             # CI、依存・契約検証
├── docs/
│   ├── requirements/              # 要件、受入条件
│   ├── architecture/              # DDD、モデル、依存規則
│   ├── adr/                       # 設計判断と変更理由
│   ├── research/                  # OSS調査、候補台帳
│   ├── implementation/            # TDD、実装順、LLM作業指示
│   ├── operations/                # 起動、復旧、予算、障害対応
│   └── integrations/              # OSSごとの検証済み接続手順
├── src/optimizer_platform/
│   ├── bootstrap/                 # DI、設定読込、起動時の組み立て
│   ├── interfaces/
│   │   ├── cli/                   # CLI entry points
│   │   └── api/                   # 将来のHTTP API
│   ├── contracts/                 # 境界間DTO、イベント、契約版
│   ├── modules/
│   │   ├── tasks/                 # Task Catalog
│   │   ├── experiments/           # 実験・予算予約・試行計画
│   │   ├── execution/             # 実行・試行状態・キャンセル
│   │   ├── evaluation/            # verifier・品質比較・gate
│   │   ├── optimization/          # 探索・候補生成・ask/tell
│   │   ├── registry/              # 不変候補版・昇格・active参照
│   │   └── operations/            # 回帰監視・停止・rollback要求
│   ├── integrations/
│   │   ├── models/                # OpenAI互換、LiteLLM等
│   │   ├── harnesses/             # Harness²、OpenHands等
│   │   ├── optimizers/            # Optuna、GEPA、DART等
│   │   ├── evaluators/            # pytest、Inspect等
│   │   ├── sandboxes/             # Docker等
│   │   └── telemetry/             # OTel、Langfuse等
│   └── infrastructure/
│       ├── persistence/           # SQLite、repository実装
│       ├── artifacts/             # 成果物ストア
│       ├── events/                # event store、outbox
│       └── secrets/               # secret参照の解決
├── tests/
│   ├── unit/modules/              # モジュール別単体試験
│   ├── contract/integrations/     # 接続先ごとの共通契約試験
│   ├── integration/               # DB、sandbox、境界連携
│   ├── e2e/                       # fakeで全ループ検証
│   └── fixtures/                  # 小さな非機密テストデータ
├── contracts/schemas/             # DTOから生成する公開JSON Schema
├── configs/
│   ├── profiles/                  # fake、local、hybrid
│   ├── experiments/               # 探索空間・予算・評価設定
│   └── policies/                  # 運用者管理の品質・実行制約
├── examples/fake_experiment/
├── migrations/                    # DB schema migration
├── scripts/                       # 開発・検証用の薄い入口
├── deploy/                        # Compose等、必要時のみ追加
├── catalog/
│   ├── dependencies.yaml          # URL、固定版、license、検証状態
│   └── integrations.yaml          # 能力、契約版、既知の制約
├── results/                       # 公開する測定結果(数字だけ)とHTMLレポート
└── var/                           # git対象外、ローカル実行時のみ
    ├── db/
    ├── runs/<experiment_id>/
    ├── artifacts/
    ├── cache/
    └── logs/
```

## 各モジュールの内部

```text
modules/<context>/
├── public.py             # 他のcontextに公開する唯一の入口
├── domain/               # 集約、値、不変条件、遷移
├── application/          # use casesとport定義
└── README.md             # 所有データ、公開契約、依存先
```

小さいモジュールではdomain.py、application.pyから始め、必要時にディレクトリへ分割する。空の階層や未使用アダプターを先行生成しない。

## 依存規則

domainは標準ライブラリ中心とし、SDK、CLI、DBに依存しない。applicationは自contextのdomainとportに依存する。他contextはpublic.pyまたはcontracts越しに利用し、内部モデルやテーブルへ直接アクセスしない。

integrationsとinfrastructureはportを実装する。bootstrapだけが具体実装を組み立てる。interfacesはapplicationを呼び出し、業務判断を持たない。contractsにはシリアライズ可能な境界型だけを置き、巨大な共通業務ロジックにしない。

Registryがactive参照を唯一所有する。Operationsはrollbackを要求し、Registryのテーブルを直接書き換えない。Experimentは予算予約を所有し、Executionは予約を取得してから開始する。

## 追加手順

新しいOSSはintegrationsの該当分類に追加し、catalog、契約試験、接続ドキュメントを同時更新する。Harness²とGEPAなどの候補生成はOptimizer port、実行部分はHarnessRunner portへ接続し、ライブラリの実際の契約を確認して分割する。

新しい業務能力は既存contextの責務に収まるか確認する。例えばRAGは初めにintegrationとして追加し、独立したデータ所有とライフサイクルが必要になった時点でcontextへ昇格する。

## データ管理

varは全体をgitignore対象とする。外部成果物ストアは設定で差し替え可能にする。秘密情報は環境またはsecret storeから解決し、設定やtraceには値を保存しない。隠しテストはoptimizerからアクセスできない別マウントに配置する。コードのディレクトリ分離だけをアクセス制御とみなさない。

契約schemaはモデルから生成し手編集しない。migrationは版管理する。依存方向を静的検査し、循環依存、context内部への参照、domainからSDKへの参照をCIで検知する。

## 資料の配置

要件はdocs/requirements、DDD・MDD・本書はdocs/architecture、TDD・実装順・LLM作業指示はdocs/implementation、OSS比較はdocs/researchに配置済み。実装骨格は空の追跡用ファイルのみで、動作実装を意味しない。
