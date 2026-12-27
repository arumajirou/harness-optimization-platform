# ドメイン設計

本書の追加仕様は[ハーネス最適化](HARNESS_OPTIMIZATION.md)と[OSS接続計画](../integrations/OSS_IMPLEMENTATION_PLAN.md)に対応する。設計要件と実装済み機能を混同しない。

## OSS境界と所有権

外部SDK/CLIはAnti-Corruption Layerで共通DTOへ変換する。上流のcandidate、score、run statusは証拠であり、本Registryの昇格権限ではない。各contextの内部DBやdomainを他contextと外部adapterが直接編集しない。

OptimizationはProposalと探索履歴、Executionは実行intentと所有プロセス、Evaluationは信頼できるverifier証跡、Registryは不変候補とdeployment世代を所有する。Operationsは復旧を要求し、Registryを迂回しない。観測sinkは投影先であり、業務状態の正本ではない。

## 追加集約と不変条件

HarnessConfigはH01–H16のsurfaceと固定ポリシー参照を持ち、変更許可範囲はExperimentが所有する。AdapterDescriptorは能力・固定版・検証状態を表す。SDK固有の型を集約に保持しない。

- 予約と実行intentを原子的に確立してから外部実行する。照合不能な結果は再送せず保留する。
- baselineとcandidateはtask・環境・verifier版で対応づける。候補自身がbaseline証拠を書き換えてはならない。
- 測定0、明示N/A、未計測、未配賦総額を区別し、省略からN/Aを推測しない。
- 同一候補を複数探索器で変更した場合、完全構成を新しいhashで再評価する。
- 外部呼出しのexactly-onceは保証しない。冪等キーと照合結果を証跡に残す。

## 境界づけられたコンテキスト

| Context | 所有する概念 | 公開契約 |
|---|---|---|
| Task Catalog | タスク、split、verifier、環境 | TaskSnapshot |
| Experiment | 実験、baseline、探索空間、予算 | TrialRequested |
| Execution | 試行、sandbox、モデル呼出し | ExecutionResult |
| Evaluation | verifier結果、品質、費用、比較 | EvaluationReport |
| Optimization | ask/tell、候補提案、探索履歴 | CandidateProposal |
| Registry | 不変版、active参照、昇格履歴 | PromotionResult |
| Operations | 回帰監視、復旧、停止 | RollbackRequested |

## 集約

Experimentは探索空間、予算予約、試行IDを管理する。Trialは一度だけ確定する実行結果を所有する。HarnessVersionは内容ハッシュで識別する不変オブジェクト。Deploymentはactiveとprevious参照、世代番号を管理する。

## 不変条件

- 評価器・安全ポリシー・隠しテストは探索器が変更できない。
- 候補生成物はデータとして保存し、任意コードをホストで直接実行しない。
- 完了試行の結果は上書きしない。再評価は新しい評価IDを発行する。
- 予算予約＋確定支出は実験上限を超えない。
- 昇格対象は評価された内容ハッシュと一致する。
- 不明な品質、費用、タイムアウトは合格扱いにしない。
- 同時昇格は世代番号で競合検知する。

## ポート

ModelBackend.generate、HarnessRunner.run、Sandbox.execute、Evaluator.evaluate、Optimizer.ask/tell、Registry.promote/rollback、Budget.reserve/settle、EventStore.appendを定義する。SDK固有オブジェクトは境界外へ漏らさない。
