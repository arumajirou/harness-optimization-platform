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

## ゲート一覧（一括承認済み 2026-12-28 chat・実行記録は gates-approval-record.md / 各 gN-* 証拠）
| ID | ゲート | 関連 ledger エントリ | 現在状態 |
|---|---|---|---|
| G1 | real API 呼出し | A15-live, optuna, opik, O08, P03, P09 | APPROVED→ATTEMPTED: 実endpoint 401（credential 無効）→ BLOCKED-resource |
| G2 | credential 使用 | A15-live, opik, autoharness, airbnb-aho, cisco-fapo | APPROVED→BLOCKED-resource（OPENAI_API_KEY 401・他 credential なし） |
| G3 | GPU | O06, agent-lightning | APPROVED・GPU存在実測（RTX 5070 Ti）→ BLOCKED-resource（公式install経路 null＋rollout LLM credential 無効） |
| G4 | Docker | P04, H12 | APPROVED→EXECUTED-PASS 2026-12-28（g4-container-isolation-evidence.json・6境界＋対照） |
| G5 | モデル download | A15-live, optuna, airbnb-aho, cisco-fapo, P09 | APPROVED→BLOCKED-resource（dataset/benchmark 出所・ライセンス未確認・catalog blocker 原文） |
| G6 | 既存 process 操作 | P10 | APPROVED→EXECUTED-PASS 2026-12-28（g6-watchdog-real-evidence.json・所有プロセス4フェーズ） |
| G7 | network 依存スキャン | P11 | APPROVED→EXECUTED-PASS 2026-12-28（commit 3d3a120・g7-osv-scan.json・54 comps 0 vulns・反事実検出実証） |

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

- 現在状態: APPROVED（chat 2026-12-28）→ ATTEMPTED: api.openai.com 実endpoint へ送信→ HTTP 401（credential 無効・コード経路は送信確認済み・A06 semantics 実測）。依存 live 項目は BLOCKED-resource で NOT_RUN 維持。証拠: g1-live-api-evidence.json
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

- 現在状態: APPROVED（chat 2026-12-28）→ BLOCKED-resource: 環境に有効な外部 credential なし（OPENAI_API_KEY 401・probe: 他キー名なし）。credential 提供後に再実行可。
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

- 現在状態: APPROVED（chat 2026-12-28）・GPU 存在実測（RTX 5070 Ti）→ BLOCKED-resource: agent-lightning install_command null（公式経路未確定）＋rollout 用 LLM credential 無効（G1 401）＋dataset 出所未確認。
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

- 現在状態: APPROVED（chat 2026-12-28）→ EXECUTED-PASS 2026-12-28: harness-opt-sandbox:latest で 6 境界実測（network 遮断＋対照因果／メモリ OOM kill 137＋対照（swap 既定による初回無効→memory-swap=memory で再測）／pids fork 拒否／read-only rootfs＋non-root uid 65534／host 不可視／mount escape 拒否）。証拠: g4-container-isolation-evidence.json・g4-isolation-trials*.log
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

- 現在状態: APPROVED（chat 2026-12-28）→ BLOCKED-resource: airbnb-aho benchmark / cisco-fapo chain dataset の出所・ライセンスが catalog blocker 原文どおり未確認 → 取得しない（正当な不実行）。確認済み出所の提示後に再計画。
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

- 現在状態: APPROVED（chat 2026-12-28）→ EXECUTED-PASS 2026-12-28: ServiceWatchdog 実既定（probe_http＋start_detached）で実プロセス4フェーズ（自動起動→異常終了licrestart→intentional_stop 再起動しない→resume 復旧）＋所有プロセスのみ・固定ポート・SIGTERM・残留なし。証拠: g6-watchdog-real-evidence.json・g6-watchdog-real-trial.log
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

- 現在状態: APPROVED（chat 2026-12-28）→ EXECUTED-PASS 2026-12-28: OSV API（api.osv.dev）へ固定 SBOM 54 コンポーネント（name＋version のみ・secret 送信なし）照会 → 既知脆弱性 0・errors 0。反事実検出実証（jinja2 2.11.3→8件・requests 2.19.0→10件）。script: scripts/osv_vulnerability_scan.py（commit 3d3a120）。証拠: g7-osv-scan.json・g7-live-scan.log
- 承認後の次計画 trigger 基準: 「依存スキャン計画（P11）: 承認＋network 経路
  （proxy/allowlist）＋vulnerability DB 出所とスキャン範囲確定時点」

## 実行記録（2026-12-28 一括承認後）
- 承認: user chat「残作業 すべて承認するので実行してください」→ 境界テンプレート記入済み: gates-approval-record.md
- EXECUTED-PASS: G4（Docker 隔離6境界）・G6（watchdog 実サービス4フェーズ）・G7（OSV 54 comps 0 vulns・commit 3d3a120）
- ATTEMPTED→BLOCKED-resource: G1（401 credential 無効）
- BLOCKED-resource: G2（有効 credential なし）・G3（公式 install 経路 null＋rollout LLM 無効）・G5（dataset 出所未確認）
- release 判定は仍然 experimental（v2 4/103・live 側未クローズ）— FINAL_REAGGREGATION.md / f17-release-manifest.json
