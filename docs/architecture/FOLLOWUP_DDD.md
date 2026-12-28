# 追加ドメイン設計　探索の再開と運用受入

[既存DDD](DDD.md) の責務を保ち、[受入基準](../implementation/FINAL_ACCEPTANCE.md) の未達を実装するための設計案。[データと状態遷移](FOLLOWUP_MDD.md) と [試験一覧](../implementation/FOLLOWUP_TDD.md) で同じ F01〜F17 を使う。

## 何を復元するか

同じ SQLite 保存先で Optuna を作り直すと、新しい Study が作成される。実験の再開フラグだけでは、どの提案を探索器に返したか判断できない。Experiment が実行の事実を、Optimization が探索履歴との対応を保持する。

| 境界 | 所有する判断・記録 | 外部に渡す契約 | 対象 |
|---|---|---|---|
| Task Catalog | 課題版、split、検証器、環境の固定 | TaskSnapshot、分割digest | F06・11 |
| Experiment | 実験ID、予算、予約と実行intent、試行の確定 | 実行要求、確定した試行と費用 | F02・05・10 |
| Optimization | 探索の識別、提案とtrialの対応、評価通知の照合 | CandidateProposal、探索再開結果 | F01・02・08・09・12〜15 |
| Execution | 許可、隔離、呼出し、取消、学習job | ExecutionResult、CostObservation、成果物参照 | F04・10・11・16 |
| Evaluation | 比較計画の照合、独立した再評価 | EvaluationReport、PromotionEvidence | F02・06・11・17 |
| Registry | 完全構成、採用世代、回帰時の復元先 | 採用結果、世代競合、復元結果 | F02・17 |
| Operations | 証拠の解決と検証、障害対応、リリース集計 | 検証結果と根拠、復旧要求 | F03・07・17 |

## 具体例　試行7の結果通知直後に停止

1. 実験Eと固定した探索仕様から探索を特定する。Eに保存済みの対応がある場合は同じ保存先で同じStudyを開く。新規作成と再開を別操作とする。
2. 提案番号7と完全構成hashを永続化する。Experimentが予約とintentを同時に確立した後でのみ実行する。実行結果と精算を記録し、Evaluationが確定した報告を返す。
3. 通知予定を保存し、Optunaへ結果を送る。成功応答の直後にプロセスが停止しても、再開時に外部のtrial番号・状態・値を保存済みの通知予定と照合できる。
4. 同じ値で既に確定していれば通知済みと記録する。対応不明や矛盾は保留し、モデルの再実行、重複精算、推測による結果の上書きを防ぐ。
5. 最良trialの完全構成を読み、選定後の独立した評価を新しいIDで行う。最終品質と費用が合格し、対象hash・baseline・世代が一致する場合に限りRegistryが採用する。

## 境界を越える処理

- 既存のOptimizer.ask/tellとfake実装は維持する。再開能力を別のportとして公開し、必須能力の欠落を起動前に検出する。bootstrap/runtime.py が実験識別子を確定した後に組み立てる。SDKをdomainから参照しない。
- SQLiteはローカル取引の境界。外部StudyやAPIとの同時commitは仮定しない。操作前の意図、外部ID、照合結果を残す。所有者の失効だけでは再送を許可しない。
- 不明費用は予約を保持する。実測超過を切り捨てず債務として記録し、新規予約を止める。観測・提案・学習・推論の費用を重複計上しない。
- Opikの観測停止時はローカル証拠で続行できる。候補生成に必要なSDKの停止時はその提案を中断する。外部のscoreや学習完了通知には昇格権限を与えない。
- 検証器、品質下限、権限、最終集合は運用者が所有する。探索器は許可された設定だけを変更する。最終集合の結果を次の提案に戻さない。
- 実行先は既定でローカルに限定する。実接続は [承認条件](../operations/APPROVAL_GATES.md) に基づく別経路で、対象、期限、予算、データ範囲を送信前に照合する。資格情報は参照名だけを扱う。

## 配置と移行

既存の contracts に境界DTO、modules/optimization に照合判断、integrations/optimizers にSDK変換、infrastructure/persistence に対応表、bootstrap/experiment_runner.py に実行順を置く。CLIは選択と表示を担当する。既存の [構造規則](DIRECTORY_STRUCTURE.md) に従い、各スライスで必要になった型だけを追加する。旧実験の曖昧な対応は手動照合対象として残す。
