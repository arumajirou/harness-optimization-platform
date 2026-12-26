# ドメイン設計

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
