# TDD実装仕様

全OSS統合と実運用releaseの完了条件は[FINAL_ACCEPTANCE.md](FINAL_ACCEPTANCE.md)のO01–O08/C01–C10/P01–P15を適用する。各必須条件へ失敗系を含むテストまたは実行証拠を対応づけ、skipを成功として数えない。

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
