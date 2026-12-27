# 実装順とOSS接続

## 推奨配置

配置の正規仕様は[DIRECTORY_STRUCTURE.md](../architecture/DIRECTORY_STRUCTURE.md)。各contextはmodules/<context>/domain・applicationに置き、外部接続はintegrations、保存はinfrastructure、入口はinterfaces、組み立てはbootstrapに配置する。

## 実装スライス

外部OSSの導入は[OSS接続計画](../integrations/OSS_IMPLEMENTATION_PLAN.md)のI0–I4で進める。各変更でH要件とAテストの対応をPRへ記載し、契約→固定版offline→許可済みliveの順を守る。

[統合プラットフォーム設計](../architecture/INTEGRATED_PLATFORM.md)に従い、以下のfake MVPを共通Control Planeの土台として完成させる。外部OSSごとの実験・候補・予算を独立管理へ分散させず、共通契約へ接続する。個別adapterの採用は契約試験後に決める。

1. モデル、不変条件、hash、設定検証。TDD 1–3を満たす。
2. fake runner、SQLite保存、予算、再開。TDD 4/10/11を満たす。
3. evaluator、品質・費用gate、registry、rollback。TDD 5–9を満たす。
4. fake CLI end-to-endと探索範囲制限。TDD 12–14を満たす。
5. OpenAI互換backend、Docker sandbox、pytest verifierを追加。
6. Optuna ask/tellを接続し、モデル・予算・再試行から探索する。
7. GEPA/DSPy、Harness²、DART、分散試行を個別アダプターとして追加。

## リポジトリと役割

| 候補 | 担当 | 接続前に確認すること |
|---|---|---|
| google-research/harness2 | 再帰的ハーネス候補生成・probe・compose | CLI/出力契約、対応executor、依存benchmark license |
| gepa-ai/gepa / DSPy | プロンプト・構成候補 | adapter API、評価予算、データ分割 |
| Optuna | 初期探索 | ask/tell、保存、並行制御 |
| Ray Tune / Ax / Nevergrad | 拡張探索 | スケジューラとoptimizerの責務重複 |
| LiteLLM / RouteLLM | provider接続・モデル選択 | OSS機能範囲、API互換、費用計測 |
| vLLM / llama.cpp / SGLang | ローカル推論 | モデル固有パラメータ、runtime版 |
| DART | 適応推論 | task適合性、draft費用、外部verifier |
| OpenHands / SWE-agent / OpenCode / Aider | 比較するハーネスexecutor | CLI、成果物、実行権限、停止 |
| Inspect AI / SWE-bench / Terminal-Bench | 開発評価 | taskとdatasetの利用条件、隔離 |
| Langfuse / Phoenix / MLflow / Opik | 観測・実験保存 | OSS版のlicense、保存範囲、重複機能 |
| Ragas / FlashRAG / BERGEN | 後続RAG評価 | corpus、retriever、評価split |

各依存は公式URL、commit/tag、SPDX license、必要機能、contract test結果をcatalog/dependencies.yamlに記録する。未検証の候補を必須依存にしない。

MVPはSQLiteとJSONLで開始し、観測サービスや分散基盤を必須にしない。Registryと探索結果保存は別責務として維持する。
