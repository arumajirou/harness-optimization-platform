# 追加実装計画　探索再開から実運用の受入まで

[設計の責務](../architecture/FOLLOWUP_DDD.md) ・ [データと状態遷移](../architecture/FOLLOWUP_MDD.md) ・ [テスト仕様](FOLLOWUP_TDD.md) ・ [実装用プロンプト](FOLLOWUP_PROMPT.md) ・ [親Issue #13](https://github.com/arumajirou/harness-optimization-platform/issues/13) ・ [Project #3](https://github.com/users/arumajirou/projects/3)

## 出発点

[PR #12](https://github.com/arumajirou/harness-optimization-platform/pull/12) 統合時の3f0b426を基準にする。固定版SDK込みのローカル試験は484件成功。[CI](https://github.com/arumajirou/harness-optimization-platform/actions/runs/52201942665) は通常481件成功・3件skip、OSS専用38件成功。これらは既存試験の結果。追加項目の実施状況はIssueと証拠で管理する。

同じ保存先からOptunaを2回構築すると、1件を確定したStudyと別に0件のStudyができた。受入台帳はC06を2製品の証拠でPASSとし、5参照が移動前のログを指す。現行CLIは外部実行を拒否する。模擬負荷は1試行100ペア。[最終受入基準](FINAL_ACCEPTANCE.md) の対象環境で全条件を検証するまでexperimentalを維持する。

## 実装順

まずF01を再現する。F03・04・05・06は独立して開始できる。先行IDはこの計画での着手順を示す。上流の実接続が保留中でも独立した契約試験を進められる。各行の完了証拠は [TDD](FOLLOWUP_TDD.md) を参照する。

| ID | 作業 | 要件 | 先行 |
|---|---|---|---|
| [F01 #14](https://github.com/arumajirou/harness-optimization-platform/issues/14) | Optunaの探索履歴を再起動後も引き継ぐ | R08 O08 C09 | なし |
| [F02 #15](https://github.com/arumajirou/harness-optimization-platform/issues/15) | 未確定のask/tellを照合し最良候補を独立再評価する | R04 R06 R08 O08 A07 A09 | F01 |
| [F03 #16](https://github.com/arumajirou/harness-optimization-platform/issues/16) | 受入台帳をOSS別80条件に分け、証拠とCLIの参照先を検証する | R10 C01–C10 P14 | なし |
| [F04 #17](https://github.com/arumajirou/harness-optimization-platform/issues/17) | ロックに基づくCIと独立したlint・型検査を整備する | R03 P01 P05 P14 | なし |
| [F05 #18](https://github.com/arumajirou/harness-optimization-platform/issues/18) | 予約・精算・容量不足・旧DB復元の障害試験を追加する | R05 R07 R09 A07 A11 P07 P08 P10 | なし |
| [F06 #19](https://github.com/arumajirou/harness-optimization-platform/issues/19) | 最終保留データで選択バイアスと再評価の境界を検証する | R04 A08 A12 P06 | なし |
| [F07 #20](https://github.com/arumajirou/harness-optimization-platform/issues/20) | 依存監査・ライセンス・認証と送信範囲の証跡を整備する | R10 H16 P11 | F04 |
| [F08 #21](https://github.com/arumajirou/harness-optimization-platform/issues/21) | Strands Evalsの実SDKで候補生成から再開まで検証する | R02 O01 C01–C10 | F03 |
| [F09 #22](https://github.com/arumajirou/harness-optimization-platform/issues/22) | Opikの観測とAgent Optimizerの提案を別経路で統合する | R05 R10 O02 A10 C01–C10 | F03 |
| [F10 #23](https://github.com/arumajirou/harness-optimization-platform/issues/23) | モデル実行経路の許可判定、usage、切替と停止を検証する | R01 A06 A15 P02 P03 P07 P10 | F05 |
| [F11 #24](https://github.com/arumajirou/harness-optimization-platform/issues/24) | 隔離した開発課題で16要素の探索・適用・評価を実証する | R02 R03 H01–H16 P04 P05 P15 | F04 |
| [F12 #25](https://github.com/arumajirou/harness-optimization-platform/issues/25) | Harness²の合成候補を完全構成に戻して再評価する | O05 A09 C01–C10 | F11 |
| [F13 #26](https://github.com/arumajirou/harness-optimization-platform/issues/26) | AutoHarnessの変更提案を隔離し許可差分だけを評価する | O03 A13 C01–C10 | F11 |
| [F14 #27](https://github.com/arumajirou/harness-optimization-platform/issues/27) | Airbnb AHOの固定ベンチマークで候補を対比較する | O04 R04 C01–C10 | F11 |
| [F15 #28](https://github.com/arumajirou/harness-optimization-platform/issues/28) | Cisco FAPOでchain全体の候補を出力し評価する | O07 A04 A09 C01–C10 | F11 |
| [F16 #29](https://github.com/arumajirou/harness-optimization-platform/issues/29) | Agent Lightningの学習とcheckpoint復旧を独立検証する | O06 R07 C01–C10 | F05 F11 |
| [F17 #30](https://github.com/arumajirou/harness-optimization-platform/issues/30) | 実負荷・回帰復旧と全リリース条件を照合する | R06 R07 O01–O08 C01–C10 P01–P15 | F02 F06 F07 F08 F09 F10 F12 F13 F14 F15 F16 |

## パッケージの扱い

- F01〜02では既存Optunaの[名前付きStudy](https://optuna.readthedocs.io/en/stable/reference/generated/optuna.create_study.html)を使用する。名前だけで所有権を決めず、再開時に保存済み仕様を照合する。
- F04〜05は開発環境でRuffと型検査器1つを固定する。既存TDDのmypy案とty案は同じ課題で診断を比較する。Hypothesisで操作の順序を生成する。F06のstatsmodelsは独立した比較検証用に限定する。
- F07はuvのロック検証・SBOM出力を再利用する。監査DBを管理できる場合はOSV-Scannerも比較する。依存一覧の作成と脆弱性照合を別記録にする。
- F08以降の実SDKは製品別の隔離環境で版とライセンスを記録する。観測用opikと提案用opik-optimizerを分ける。Harborは再現可能な開発課題に必要な場合に比較する。追加依存の採用は各Issueで判断する。

## 進捗の記録

IssueはReady → In progress → In review → Doneで扱う。先行未達はBacklog。Evidence欄に再現可能な検証記録を残す。実行結果の生ログ、認証情報、私有データはリポジトリに含めない。[運用上の許可条件](../operations/APPROVAL_GATES.md) と [実行ポリシー](EXECUTION_POLICY.md) を適用する。設計資料の公開で実装Issueを閉じない。
