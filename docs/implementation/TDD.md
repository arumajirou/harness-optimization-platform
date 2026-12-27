# TDD実装仕様

全OSS統合と実運用releaseの完了条件は[FINAL_ACCEPTANCE.md](FINAL_ACCEPTANCE.md)のO01–O08/C01–C10/P01–P15を適用する。各必須条件へ失敗系を含むテストまたは実行証拠を対応づけ、skipを成功として数えない。

## OSS統合の追加受入テスト

以下は実装すべきテスト契約であり、現時点の成功件数を意味しない。各adapterに同じ契約を適用する。詳細は[OSS接続計画](../integrations/OSS_IMPLEMENTATION_PLAN.md)。

| ID | Given / When / Then | レベル |
|---|---|---|
| A01 | 未対応surfaceを要求→起動・課金前に拒否 | contract |
| A02 | 省略費用→unknown、昇格不可 | unit/contract |
| A03 | JSON/SQLite round-trip→0/N/A/unknownを保持 | integration |
| A04 | 設定export→再importで完全構成hash一致 | contract |
| A05 | 壊れたJSON/非ゼロexit→PASSにしない | contract |
| A06 | 外部timeout→状態不明なら予約保留、盲目的再送なし | integration |
| A07 | 予約/intent/結果/決済/評価/昇格の各境界でcrash→正しく復旧 | fault injection |
| A08 | baselineの失敗・異なるtask版・改ざん証跡→保留または拒否 | unit/integration |
| A09 | candidate合成→最終構成の再評価必須 | integration |
| A10 | telemetry停止→業務DBと昇格証拠を破壊しない | integration |
| A11 | 同時予約・同時昇格→総予算と世代を保つ | concurrency |
| A12 | test splitを探索器が要求→アクセス拒否 | integration |
| A13 | 範囲外workspace変更→候補拒否、親版不変 | sandbox |
| A14 | runtime再起動・取消→所有するprocessのみ操作 | integration |
| A15 | 同一task集合の小規模実接続→品質・費用・復旧の証跡 | opt-in live |

H01–H16の各surfaceには設定をexecutorが実際に適用した証拠が必要。キーを保存するだけの実装を完了としない。H06/H16では必須検査・権限上限を緩める提案の拒否を検証する。

## 検証段階

通常CIはfake/mock契約とSQLiteで外部課金なし。固定版OSSのoffline試験は別job、live試験は予算と実行許可を必須とする。依存未導入によるskipを実接続成功として数えない。Student-t等の数値計算は信頼できる参照値で照合し、二値・小標本・分散ゼロの適用限界を明記する。成功タスク数を連続scoreの暗黙閾値で推測しない。

各スライスは失敗するテストを先に追加し、最小実装、リファクタの順に進める。fake model、fake clock、in-memory registryで外部課金なしに検証する。

| 順 | テスト名 | Given / When / Then |
|---|---|---|
| 1 | test_harness_hash_is_stable | 同一構成を順序違いで入力しても同じhash |
| 2 | test_invalid_budget_rejected | 負額、未知通貨、上限不足を拒否 |
| 3 | test_trial_finishes_once | 終端試行への二重確定を拒否 |
| 4 | test_resume_skips_completed | 中断再開でも完了済み呼出し数が増えない |
| 5 | test_quality_regression_blocks | 安くても品質下限未達はFAIL |
| 6 | test_insufficient_evidence_holds | サンプル不足・不明費用はINCONCLUSIVE |
| 7 | test_promote_uses_evaluated_hash | 評価後の候補改変は拒否 |
| 8 | test_concurrent_promotion_conflicts | 古いgenerationでの昇格は競合 |
| 9 | test_rollback_restores_previous | 回帰イベントで直前正常hashに復旧 |
| 10 | test_budget_reservations_are_atomic | 並列実行でも予約合計が上限以下 |
| 11 | test_timeout_preserves_reservation | 不明課金を無料として解放しない |
| 12 | test_hidden_tests_not_exposed | optimizer入力にtest内容が含まれない |
| 13 | test_optimizer_cannot_edit_gate | 探索対象外フィールドの提案を拒否 |
| 14 | test_fake_end_to_end | fake実験から合格候補昇格・回帰復旧まで完了 |

## 契約・統合テスト

全ModelBackendへ共通契約テストを適用する。非対応のreasoning設定は明示エラーまたは記録付き代替とし、黙って破棄しない。Docker統合ではネットワーク、マウント、timeout、後片付け、成果物収集を検証する。

品質はbaselineとの差の片側信頼下限が−許容劣化幅以上であることを検証する。単なる有意差なしを非劣性と解釈しない。繰り返し探索による選択バイアスと多重比較は独立再確認セットで扱う。

## 実行

提案: Python 3.12、uv、pytest、Hypothesis、Ruff、mypy。単体 → 契約 → SQLite統合 → Docker → 小規模モデル実測の順。実測は明示的な予算設定を必須にする。
