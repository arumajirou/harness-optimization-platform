# 統合プラットフォーム設計

## 確定した方向

既存OSSと本リポジトリの能力を統合する。単一の利用入口、実験ID、候補ID、評価契約、予算、昇格履歴を持ち、内部の実行ハーネスと最適化器は差し替え可能とする。以下の個別OSS割当は接続検証前の提案であり、直接連携できる保証ではない。

## 責務の所有

本リポジトリはControl Planeを所有する。Experimentは総予算と試行予約、Executionは実行状態と冪等性、Evaluationは独立した品質判定、Registryは候補版とactive参照、Operationsは回帰監視と復旧要求を担当する。

| 能力 | 接続候補 | 統合方針 |
|---|---|---|
| 設定・数値・プロンプト探索 | Strands Evals、Optuna | まず1つの探索経路で検証する |
| 再帰的ハーネス改善 | Harness²、AutoHarness、Airbnb AHO | 別々のOptimizer adapterとして比較する |
| プロンプト改善 | GEPA、DSPy、Opik Optimizer | 同じ候補契約を返す |
| 実行 | fake runner、OpenHands、SWE-agent、OpenCode | HarnessRunner port、実行環境を隔離する |
| モデル呼出し | OpenAI互換、LiteLLM、vLLM、llama.cpp | backend能力と費用内訳を公開する |
| 思考予算 | DART等 | 呼出し方針の候補を生成する |
| 観測・評価UI | OpikまたはLangfuse/Phoenix | 初期に基準を1つ選びイベントを転送する |
| 重み学習 | Agent Lightning | MVP後の独立Training portで検討する |

外部の評価スコアは証拠として取り込むが、昇格判断はEvaluation contextが行う。外部OSSが推奨した候補をそのままactiveにしない。

## 共有契約

CandidateProposalはoptimizer種別、親候補hash、変更範囲、構成差分、必要なbackend能力を持つ。ExecutionResultは構成hash、task版、環境版、出力参照、終了状態、model/tool呼出し、費用内訳を持つ。EvaluationReportは品質・費用・不確実性とgate結果を持つ。

費用は対象agent、候補生成モデル、reflection、judge、再試行、ローカル資源を分離して合計する。計測できない費用はunknownとし、無料扱いしない。外部OSS独自の予算が総費用を網羅しない場合もControl Planeで補う。厳格な予約・呼出し計測を仲介できないadapterは研究実行専用とし、自動適用を無効にする。

## 実行経路

```mermaid
flowchart TD
  UI[CLI / 将来のWeb UI] --> CP[Control Plane]
  CP --> OPT[選択したOptimizer adapter]
  OPT --> C[不変候補Registry]
  C --> EX[隔離したHarnessRunner]
  EX --> MODEL[Local / API model]
  EX --> EV[独立Verifier / 品質・費用Gate]
  EV --> CP
  CP --> DEP[原子的昇格 / 監視 / Rollback]
  CP --> OBS[共通イベント / 観測UI]
```

## 組み合わせ規則

初期は1実験につき1つの探索責任者を選ぶ。複数最適化器を使うときは、順序、変更対象、総予算配分をExperimentに明記する。例: Optunaで数値設定を探索→GEPAでプロンプト改善→独立評価。各段階で候補hashを更新し、最終構成全体を再評価する。別々に良かった変更の合成が良いとは仮定しない。

同時探索は親候補を固定した別候補として実行し、共有active構成を編集させない。内部で再試行やサブ探索を行うOSSは、その呼出しも上位予算と追跡へ含める。対応能力、キャンセル、再開、設定export、費用計測をadapterのcapabilityとして宣言する。

## 実装順

1. 既存fake MVPの実装と仕様適合を確認し、停止・DB・予算・品質判定の問題を解消する。
2. 統一契約、adapter登録、共通イベント、能力宣言の契約テストを追加する。
3. Strands EvalsまたはOptunaの1経路を検証し、Opik等の観測接続を追加する。
4. Harness²、AutoHarness、AHO、GEPAを個別に接続し、同一タスク・予算で比較する。
5. 合成探索、RAG、メモリ、ツール方針、推論runtime設定へ拡張する。
6. CLIと同じapplication API上にWeb UIを追加する。学習機能は別段階とする。

## 統合の受入条件

- optimizerを切り替えてもTask、評価、昇格契約が変わらない。
- 探索・judgeを含む全呼出しを追跡し、不明費用で自動昇格しない。
- 外部adapterが落ちても状態を復元でき、完了済み試行を不用意に再課金しない。
- 候補を合成した場合、合成後の完全構成hashを再評価する。
- 観測サービス障害と業務トランザクションの失敗を分離する。
- 外部OSSの契約試験と固定版記録がある。未対応機能を黙って無視しない。
