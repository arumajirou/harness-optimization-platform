# 承認ゲートパッケージ（Phase C/D の触发条件）

live 項目（承認ゲート対象）の承認申請パッケージと「承認後の次計画」trigger 基準。
**本文書は準備のみ**: ゲート実行（API 呼出し / GPU / Docker / download / network）は
この task の範囲外で、実施していない（ROADMAP §7: 未承認のまま実行しない）。
- ゲート表出典: [FULL_COMPLETION_ROADMAP.md](../implementation/FULL_COMPLETION_ROADMAP.md) §7（実接続時の承認ゲート）
- 実装順指示: [FINAL_ACCEPTANCE.md](../implementation/FINAL_ACCEPTANCE.md) —「許可がないことを実装不能と混同せず、mock・契約・運用準備を先に完成させる」
- 運用手順相互参照: [RUNBOOK.md](RUNBOOK.md)（§3 停止手順: 所有プロセスのみ）
- ledger 参照: `catalog/acceptance_ledger.yaml` の gate 依存エントリ note が本文書の G1–G7 を参照（status 変更なし、pin 不変）

## 共通ルール（全ゲート）
1. 個別承認なしに実行しない（ROADMAP §7）。承認申請前に下記境界項目テンプレートを全て記入する。
2. 秘密情報は証跡・コミットに含めない: credential は参照名のみ、値は証跡に残さない（G2）。
3. 承認後は各ゲートの trigger 基準に従い別計画を書き、実行証拠を
   `var/runs/full-completion-20261227/RUN_LOG.md`（var/ は Git 管理外）に記録する。
4. skip≠PASS: ゲート未承認の項目は ledger で NOT_RUN/BLOCKED のまま（分子不入）。
5. 許可がないことを実装不能と混同しない: mock・契約・運用準備は先に完成済み
   （A15-contract、OSS offline 契約、RUNBOOK 試行 — FINAL_ACCEPTANCE.md）。

## ゲート一覧（現在状態: 全て NOT_RUN）
| ID | ゲート | 関連 ledger エントリ | 現在状態 |
|---|---|---|---|
| G1 | real API 呼出し | A15-live, optuna, opik, O08, P03, P09 | NOT_RUN |
| G2 | credential 使用 | A15-live, opik, autoharness, airbnb-aho, cisco-fapo | NOT_RUN |
| G3 | GPU | O06, agent-lightning | NOT_RUN |
| G4 | Docker | P04, H12 | NOT_RUN |
| G5 | モデル download | A15-live, optuna, airbnb-aho, cisco-fapo, P09 | NOT_RUN |
| G6 | 既存 process 操作 | P10 | NOT_RUN |
| G7 | network 依存スキャン | P11 | NOT_RUN |

## G1 real API 呼出し（A15/I3/P03）
- 必要条件: 予算・データ境界・credential の明示と個別承認（ROADMAP §7）;
  固定版（パッケージ/モデルの版と hash）の記録; 証跡に secret を残さない。
- 境界項目テンプレート（承認申請前に記入）:

  | 項目 | 値 |
  |---|---|
  | 予算 | 未定 |
  | データ境界 | 未定 |
  | credential 参照名 | 未定（G2 参照、値は書かない） |
  | 資源上限 | 未定（呼出し回数/タイムアウト） |
  | 承認者 | 未定 |
  | 失効日 | 未定 |

- 現在状態: NOT_RUN
- 承認後の次計画 trigger 基準: 「live smoke 計画（Optuna I3 / opik I3-I4 / A15 / P03 / O08）:
  本ゲート承認＋固定版＋budget 確定＋データ境界確定時点」

## G2 credential 使用
- 必要条件: secret は参照名のみ、値は証跡に残さない（ROADMAP §7）;
  使用範囲・保存先・失効の明示と個別承認。
- 境界項目テンプレート（承認申請前に記入）:

  | 項目 | 値 |
  |---|---|
  | 予算 | 未定（G1 と共用時の外部課金） |
  | データ境界 | 未定（credential の送達先/保存先） |
  | credential 参照名 | 未定（参照名のみ、値禁止） |
  | 資源上限 | 未定（使用範囲/呼び出し数） |
  | 承認者 | 未定 |
  | 失効日 | 未定 |

- 現在状態: NOT_RUN
- 承認後の次計画 trigger 基準: 「credential 使用計画（autoharness/airbnb-aho/cisco-fapo の
  model/API credential、opik server）: 承認＋credential 参照名登録（値は証跡外）＋範囲/失効日確定時点」

## G3 GPU
- 必要条件: 資源と上限の明示、学習は別環境（ROADMAP §7）;
  学習と推論の予算・artifact の分離（FINAL_ACCEPTANCE.md 実装順 5: O06 は別学習環境）。
- 境界項目テンプレート（承認申請前に記入）:

  | 項目 | 値 |
  |---|---|
  | 予算 | 未定 |
  | データ境界 | 未定（訓練 dataset の出所とライセンス） |
  | credential 参照名 | 未定 |
  | 資源上限 | 未定（GPU 種別/台数/実行時間） |
  | 承認者 | 未定 |
  | 失効日 | 未定 |

- 現在状態: NOT_RUN
- 承認後の次計画 trigger 基準: 「別環境学習計画（O06 / agent-lightning）: 承認＋GPU 資源上限
  ＋別環境と予算/artifact 分離確定時点」

## G4 Docker
- 必要条件: 実隔離・mount/通信/資源/権限の境界検証（ROADMAP §7）;
  escape 防止設定の確認（P04 blocker 文脈）。
- 境界項目テンプレート（承認申請前に記入）:

  | 項目 | 値 |
  |---|---|
  | 予算 | 未定 |
  | データ境界 | 未定（mount 範囲/ボリューム） |
  | credential 参照名 | 未定 |
  | 資源上限 | 未定（CPU/mem/実行時間） |
  | 承認者 | 未定 |
  | 失効日 | 未定 |

- 現在状態: NOT_RUN
- 承認後の次計画 trigger 基準: 「container 隔離検証計画（P04 / H12 Docker surface）:
  承認＋境界検証設計（mount/通信/資源/権限/escape 防止）＋資源上限確定時点」

## G5 モデル download
- 必要条件: ライセンス・容量・出所の確認と承認（ROADMAP §7）;
  固定版（commit/hash）の記録; 学習 dataset 取得も同一許可系（FINAL_ACCEPTANCE.md）。
- 境界項目テンプレート（承認申請前に記入）:

  | 項目 | 値 |
  |---|---|
  | 予算 | 未定（容量/転送） |
  | データ境界 | 未定（dataset ライセンスと出所） |
  | credential 参照名 | 未定 |
  | 資源上限 | 未定（容量 GB/件数） |
  | 承認者 | 未定 |
  | 失効日 | 未定 |

- 現在状態: NOT_RUN
- 承認後の次計画 trigger 基準: 「モデル/dataset download 計画（A15-live / optuna /
  airbnb-aho benchmark / cisco-fapo chain dataset / P09）: 承認＋ライセンス/容量/出所確認
  ＋固定版（commit/hash）＋容量上限確定時点」

## G6 既存 process 操作
- 必要条件: 所有プロセスのみ操作、対象確認必須（ROADMAP §7）;
  既存 process/data への無危害（P10 blocker 文脈: disk-full 状況を既存 process/data に無危害で作成する手段がない）。
- 境界項目テンプレート（承認申請前に記入）:

  | 項目 | 値 |
  |---|---|
  | 予算 | 未定 |
  | データ境界 | 未定（操作対象のデータ範囲） |
  | credential 参照名 | 未定（N/A 可） |
  | 資源上限 | 未定（操作対象プロセス数/時間） |
  | 承認者 | 未定 |
  | 失効日 | 未定 |

- 現在状態: NOT_RUN
- 承認後の次計画 trigger 基準: 「既存 process 操作計画（P10 disk-full 検証等）: 承認
  ＋対象プロセス特定（所有確認）＋無危害な隔離手段（所有 quota/tmpfs 等）
  ＋復旧手順確定時点」

## G7 network 依存スキャン
- 必要条件: vulnerability DB への network アクセス（環境に offline vulnerability DB なし、
  P11 blocker 文脈）; スキャン範囲・経路の明示と個別承認。
- 境界項目テンプレート（承認申請前に記入）:

  | 項目 | 値 |
  |---|---|
  | 予算 | 未定 |
  | データ境界 | 未定（外部送信範囲: 依存リストのみ、secret 送信なし） |
  | credential 参照名 | 未定 |
  | 資源上限 | 未定（スキャン対象数/時間） |
  | 承認者 | 未定 |
  | 失効日 | 未定 |

- 現在状態: NOT_RUN
- 承認後の次計画 trigger 基準: 「依存スキャン計画（P11）: 承認＋network 経路
  （proxy/allowlist）＋vulnerability DB 出所とスキャン範囲確定時点」
