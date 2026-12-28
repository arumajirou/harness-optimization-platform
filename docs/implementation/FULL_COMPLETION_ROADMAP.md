# 全体完了ロードマップ（棚卸しと段階的実装・検証計画）

作成日: 2026-12-27。対象: `arumajirou/harness-optimization-platform`。
本書は現状棚卸しと計画であり、完了を宣言するものではない。コード変更・外部接続は行っていない。

## 0. 読み方と出典

- 実装状況の一次情報: `docs/integrations/REMAINING_STATUS.md`（41項目）、`docs/implementation/COMPLETION_MATRIX.md`（R/H/A/OSS）、`docs/integrations/OSS_ADAPTER_STATUS.md`、`catalog/oss_adapters.yaml`、`catalog/dependencies.yaml`、`catalog/integrations.yaml`。
- 完了基準: `docs/implementation/FINAL_ACCEPTANCE.md`（O01–O08 / C01–C10 / P01–P15）。
- 実行証跡: `var/runs/remaining-implementation-20261227/RUN_LOG.md`、`.superpowers/sdd/2026-12-27-local-extended-harness-executors/progress.md`。
- 判定は「code/tests の証拠」にのみ基づく。研究資料・接続候補・fake/mock の成功を実接続や完了とみなさない。
- 状態の時制: §2.5・§4・§8 の状態は 2026-12-27 時点（本書コミット時）のスナップショット。現在の検証済み状態の単一情報源は `catalog/acceptance_ledger.yaml`（`PYTHONPATH=src python3 -m optimizer_platform.interfaces.cli.main acceptance status`）。M1/M2・P01–P15 のその後の充足は ledger を参照。

## 1. 目的・非目標・制約

### 目的
- プロジェクト全体の全機能と全外部リポジトリ統合を「完了」にするための、現状棚卸しと段階的な実装・検証計画を1枚にまとめる。
- 完了の定義は `FINAL_ACCEPTANCE.md` の必須条件（O/C/P）と41項目 matrix（R/H/A）の両方を証拠で埋めること。

### 非目標（本書では行わない）
- コード変更、依存の導入、外部接続、実API呼出し、credential 使用、GPU、Docker、モデル download、既存 process の停止・再起動。
- evaluator、hidden tests、quality floor、operator policy の最適化（Slice 3 は除外）。
- ライセンス未確定の第三者 source tree の取り込み。

### 制約
- 実装は TDD（Red→Green）で、skip を PASS に数えない。
- 未検証の version / license / API mapping を断定しない。
- 証拠がない項目は complete とせず `UNRESOLVED` / `NOT_RUN` と明記する。
- 公開ライセンスは未選択。プラットフォーム自体のライセンスは別途管理。

## 2. 全機能 inventory

判定は `complete` / `partial` / `unstarted`。`partial` は重み 0.5。進捗は `(complete + 0.5 × partial) / 総数`。

### 2.1 要件 R01–R10（`REQUIREMENTS.md`）

| ID | 要件 | 判定 | 証拠・残作業 |
|---|---|---|---|
| R01 | 実行先抽象化 | complete | `integrations/fakes.py`、`sandboxes/local.py`、`models/model_runner.py`。実外部APIは `NOT_RUN`。 |
| R02 | ハーネス候補 | complete | 不変完全構成候補と H surface、保護 policy、stable hash。未対応 surface は明示拒否。 |
| R03 | 開発評価 | complete | allowlist local workspace の subprocess 実行。container/VM は `NOT_RUN`。 |
| R04 | 品質維持 | complete | paired 非劣性 gate、品質下限、cost gate の実行パスとテスト。 |
| R05 | 費用削減 | complete | zero/N/A/unknown cost、mock usage、永続化。live price validation は `NOT_RUN`。 |
| R06 | 自動適用 | complete | evaluated hash の CAS promotion と競合 rejection。 |
| R07 | 復旧 | complete | rollback、crash recovery（settlement/dispatch/finalize/evaluation/promotion）。 |
| R08 | 再開 | complete | durable execution intent と重複 dispatch 防止。 |
| R09 | 予算 | complete | atomic reservation、budget snapshot、execution intent の SQLite 永続化。 |
| R10 | 証跡 | complete | Evidence/Promotion manifest と model/tool hash-only provenance。外部 artifact store は範囲外。 |

### 2.2 ハーネス H01–H16（`HARNESS_OPTIMIZATION.md`）

| ID | 対象 | 判定 | 証拠・残作業 |
|---|---|---|---|
| H01 | タスク分解 | complete | `max_subtasks`/`order` を selector へ mapping、実呼出し順と同一タスク集合の paired gate。 |
| H02 | Supervisor/Worker | complete | `LocalHarnessExecutor` の委譲、役割別費用、workspace 分離を local subprocess で検証。 |
| H03 | 計画 | complete | planner/replan の呼出し計上と費用、timeout 時自動 replan 禁止。 |
| H04 | ツール | complete | command/tool allowlist と priority による許可ツール選択。 |
| H05 | 再試行 | complete | known nonzero retry、timeout 時盲目再送防止。 |
| H06 | 検証 | complete | mandatory/allowed verifier、verification order、独立 verifier。 |
| H07 | 停止 | complete | bounded timeout、timeout 再送防止、process-group cleanup。 |
| H08 | コンテキスト | complete | history/related files、compression、`max_chars` truncation と context metadata。 |
| H09 | メモリ | complete | `LocalMemory` の save/search/forget、context 注入、test-split/secret 拒否。 |
| H10 | エージェント数 | complete | 役割別コマンド・費用、最大8並列、workspace 分離、conflict 計測。 |
| H11 | 実行方式 | complete | sequential/parallel/DAG/event-driven、dependency/input flow、invalid graph 拒否。 |
| H12 | 作業環境 | complete | verified `local` profile のみ有効、未検証 profile は workspace 作成前に拒否。Docker 等 `NOT_RUN`。 |
| H13 | 差分管理 | complete | `allowed_paths` 違反 reject、`revert_on_failure` 復旧。未検証 `auto_fix` 拒否。 |
| H14 | スキル | complete | fixed-version skill、trigger/false-trigger 記録、version/empty-trigger 検証、実行 allowlist。 |
| H15 | 監査 | complete | output/config redaction、applied-surface metadata、model/tool hash-only provenance。 |
| H16 | セキュリティ | complete | command allowlist、fresh workspace isolation、安全な security control。外部 guardrail `NOT_RUN`。 |

### 2.3 統合契約 A01–A15（`TDD.md`）

| ID | 契約 | 判定 | 証拠・残作業 |
|---|---|---|---|
| A01 | capability 拒否 | complete | startup/billing 前の拒否を runtime/config test で検証。 |
| A02 | unknown cost | complete | unknown cost を promotion に使わない。 |
| A03 | cost round-trip | complete | zero/N/A/unknown と config round-trip。 |
| A04 | export/import | complete | candidate/adapter export/import と完全構成 hash。 |
| A05 | CLI 破損入力 | complete | malformed JSON、nonzero upstream、protected context。 |
| A06 | timeout 保持 | complete | timeout を再送せず uncertain execution を保留。 |
| A07 | crash recovery | complete | 15件の fault-injection/recovery test で各境界を検証。 |
| A08 | trusted baseline | complete | trusted baseline と tamper rejection。 |
| A09 | 合成再評価 | complete | final composed hash と再評価。 |
| A10 | telemetry 非阻害 | complete | telemetry failure が promotion を阻害しない。 |
| A11 | 同時予約/昇格 | complete | concurrent reservation/promotion の競合検証。 |
| A12 | hidden/test split | complete | hidden/test-split context と protected context の reject。 |
| A13 | diff scope | complete | local diff scope の enforcement。 |
| A14 | process lifecycle | complete | owned model-server lifecycle と sandbox process-group cancellation。既存 process は停止しない。 |
| A15 | live 実接続 | **partial（0.5）** | `LiveCallPolicy` の opt-in validation contract まで。paid live call / model download は個別承認・budget/data/credential 境界待ちで `NOT_RUN`。 |

### 2.4 集計（local scope）

- 総数 41（R10 + H16 + A15）。complete 40、partial 1（A15）、unstarted 0。
- 進捗 `(40 + 0.5 × 1) / 41 = 98.78%`。
- 注意: これは「承認済み local subprocess/contract 範囲」の集計であり、実接続・運用検証を含むプロジェクト全体ではない。

### 2.5 未完了の機能（local scope 外）

| 項目 | 状態 | 根拠 |
|---|---|---|
| A15 live 実接続 | partial | live 証拠なし。`NOT_RUN`。 |
| M1（deferred） | unstarted | A15 の no-I/O monkeypatch test 未追加。 |
| M2（deferred） | unstarted | extended runtime candidate の E2E 証跡未追加。 |
| Docker/VM/GPU sandbox | unstarted | `H12` の container/VM profile は `NOT_RUN`。 |
| 実運用 P01–P15 | unstarted | `FINAL_ACCEPTANCE.md` の運用条件は未検証。 |
| OSS 実接続 I3/I4 | unstarted（Optuna/Opik 以外） | 後述 registry 参照。 |

## 3. 外部リポジトリ registry

`catalog/oss_adapters.yaml`（verified_at 2026-12-27）と `catalog/dependencies.yaml`（verified_at 2026-12-26）に基づく。stage は `OSS_ADAPTER_STATUS.md` の定義（I0 契約のみ / I1 fake 契約 / I2 固定版 offline / I3 許可済み live smoke / I4 独立評価＋昇格・復旧）。

### 3.1 最適化・観測 adapter（`oss_adapters.yaml`）

| id | 公式 URL | 固定 revision | license | stage | 実装・実接続状況 | 未検証事項 |
|---|---|---|---|---|---|---|
| optuna | github.com/optuna/optuna | `aee308a`（v5.1.0） | MIT | **I4** | offline mock E2E 検証済み（Ask/Tell、mock HTTP、昇格・再開・rollback） | paid live call、モデル download なし |
| opik | github.com/comet-ml/opik | `5129fc3` | Apache-2.0 | **I2** | 固定 SDK の loopback offline 検証済み | live server/credential、I3/I4 未検証 |
| strands | github.com/strands-agents/evals | `8170dcf` | Apache-2.0 | I0 | 公式契約のみ。adapter 未実装 | optimization-extra offline test 未実施 |
| harness2 | github.com/google-research/harness2 | `6868817` | Apache-2.0 | I0 | 公式契約のみ | executor/benchmark 依存、固定版 offline run 未検証 |
| autoharness | github.com/kayba-ai/autoharness | `7cfd52e` | MIT | I0 | 公式契約のみ | workspace、benchmark command、credential 未解決 |
| airbnb-aho | github.com/airbnb/agent-harness-optimizer | `0d7652b` | Apache-2.0 | I0 | 公式契約のみ | dataset、credential、benchmark bridge 未解決 |
| agent-lightning | github.com/microsoft/agent-lightning | `3c7741d` | MIT | I0 | 公式契約のみ | GPU/verl/vLLM、live training 承認、checkpoint 評価未解決 |
| cisco-fapo | github.com/cisco-foundation-ai/fully-automated-prompt-optimization | `2b00a75` | Apache-2.0 | I0 | 公式契約のみ | tenant config、credential、chain dataset 未解決 |

### 3.2 追加 optimizer / telemetry / training（`dependencies.yaml`、すべて fake 契約のみ）

| name | revision | license | contract | real connection |
|---|---|---|---|---|
| agentopt | `35aca94` | Apache-2.0 | fake client PASS | `NOT_RUN` |
| gepa | `a1c0d03` | MIT | fake client PASS | `NOT_RUN` |
| dspy_gepa | `d6efe94`（3.5.1） | MIT | fake client PASS | `NOT_RUN` |
| opik（telemetry） | `5129fc3`（2.5.17） | Apache-2.0 | fake client PASS | `NOT_RUN` |
| agent_lightning（training） | `3c7741d`（1.0.4） | MIT | fake client PASS | `NOT_RUN`（既定無効） |

### 3.3 コンテキスト圧縮候補（`dependencies.yaml` / `integrations.yaml`、すべて未実行）

| name | license | status | 阻害要因 |
|---|---|---|---|
| rtk | Apache-2.0 + BUSL-1.1 | NOT_RUN | offline build 失敗（codepage 0.1.2/0.1.3）、BUSL レビュー未 |
| headroom | Apache-2.0 | NOT_RUN | offline `uv sync` 失敗（litellm wheel 未キャッシュ） |
| context-mode | Elastic-2.0 | INCONCLUSIVE | host hooks/MCP と Node ≥24.15 が必要 |
| claude-mem | Apache-2.0 | INCONCLUSIVE | 別 fixture・品質契約が必要 |
| billion-context | MIT | INCONCLUSIVE | 実モデル/プロキシ統合が未成熟 |
| tare | MIT | NOT_RUN | offline Cargo build 失敗（fastembed 欠落） |
| context-compress | MIT | NOT_RUN | offline `npm ci` 失敗（hono tarball 未キャッシュ） |
| lclm | NOASSERTION | INCONCLUSIVE | ライセンス・checkpoint・GPU・dataset 未解決 |

### 3.4 registry の総括

- 実接続（I3 以上）を確認できているのは **Optuna（I4, offline mock）と Opik（I2, loopback offline）のみ**。
- その他は I0（契約調査）または fake 契約のみ。すべて「実接続済み」とは言えない。
- ライセンス未確定（lclm=NOASSERTION、rtk=BUSL 併用）は実行前に解決が必要。

## 4. 残作業と依存関係

依存の順序（手前が前提）:

1. **共通契約の固定**（R/H/A の executor が設定を実際に適用する証拠、`FINAL_ACCEPTANCE.md` P15）。
2. **local 実行の完了**（A15 の opt-in live 契約、M1/M2 の deferred 解消）。
3. **外部接続の段階化**（I0→I1→I2→I3→I4。adapter ごとに固定版・license・契約試験を先に確定）。
4. **運用検証**（P01–P15。clean install、隔離、実 task、soak、監視、rollback 実測）。

依存の要点:
- A15 は live 証拠なしでは complete にならない。個別承認・budget/data/credential 境界が前提。
- OSS の I3/I4 は live 承認と固定版 offline 試験の両方が必要。fake 成功では代替できない。
- 運用検証（P）は local 実行と外部接続の両方が揃ってからでないと意味がない。
- ライセンス未解決の候補（lclm、rtk）は実行・取り込みを保留する。

## 5. フェーズ別ロードマップ

各フェーズは「fake/local → contract → 承認済み外部接続 → 運用検証」の順を adapter 単位で反復する。

### Phase A: local 完了の仕上げ
- A15 を opt-in live 契約まで完成（M1 の no-I/O monkeypatch test を追加）。
- M2 の extended runtime candidate E2E 証跡を追加。
- 完了条件: A15 が live 契約テストで Green、M1/M2 の証跡が `var/runs` に残る。

### Phase B: 共通契約の強化
- H01–H16 各 surface で「executor が設定を適用した」証拠を補強（P15）。
- A01–A15 の境界テストを維持し、skip を増やさない。
- 完了条件: 全 surface の適用証拠と契約テストが Green。

### Phase C: 外部接続（adapter 単位）
- Optuna/Opik を I3（許可済み live smoke）へ。以降 O01–O08 の C01–C10 を adapter ごとに充足。
- Strands / Harness² / AutoHarness / AHO / Cisco FAPO / Agent Lightning を I0→I1→I2 へ。
- 各 adapter: 固定版・license・契約試験・offline 試験を先に、live は個別承認後。
- 完了条件: 各 adapter の C01–C10 が PASS/BLOCKED/NOT_RUN で記録され、skip がない。

### Phase D: 運用検証
- P01–P15 を埋める（clean install、隔離、実 task、soak、監視、rollback 実測）。
- 完了条件: 全必須条件が PASS になった環境のみ operationally verified。

## 6. 各項目の TDD と受入条件

共通規則（`TDD.md` / `EXECUTION_POLICY.md`）:
- 各スライスはまず失敗するテストを書き、Red を確認し、最小実装で Green にする。
- skip を成功と数えない。fake/mock の成功を実接続とみなさない。
- 各スライスの後に変更ファイル・テストコマンドと結果・未解決点を `var/runs/<run_id>/RUN_LOG.md` に記録。

項目別の受入条件（例）:

| 項目 | Red（失敗テスト） | Green（受入） | 証跡 |
|---|---|---|---|
| A15 live 契約 | live 呼出しを要求するテストが拒否される | opt-in 承認時のみ進行し、境界外は拒否 | `test_live_call_policy.py` |
| M1 no-I/O | socket/download を monkeypatch した absence test | I/O が発生しないことを直接証明 | 新規 test |
| OSS I2 | 固定版 offline 契約テスト | 実 SDK/CLI を共通 DTO へ変換（C03） | `tests/contract/integrations/<id>/` |
| OSS I3 | 許可済み live smoke | task・環境・設定 hash と結果を保存（C07） | run log + artifact digest |
| P04 隔離 | mount/通信/資源/権限の境界テスト | 脱出防止設定を検証 | integration test |

テストコマンド（既存）:
```bash
PYTHONPATH=src python3 -m pytest tests -o addopts='' -q
PYTHONPATH=src /mnt/e/huggingface/tmp/opencode/optuna-venv/bin/python -m pytest tests -o addopts='' -q
```

## 7. 実接続時の承認ゲート

以下は個別承認が必要であり、未承認のまま実行しない。

| ゲート | 条件 | 現在の状態 |
|---|---|---|
| real API 呼出し | 予算・データ境界・credential の明示と個別承認 | `NOT_RUN` |
| credential 使用 | secret は参照名のみ、値は証跡に残さない | `NOT_RUN` |
| GPU | 資源と上限の明示、学習は別環境 | `NOT_RUN` |
| Docker | 実隔離・mount/通信/資源/権限の境界検証 | `NOT_RUN` |
| model download | ライセンス・容量・出所の確認と承認 | `NOT_RUN` |
| 既存 process 停止・再起動 | 所有プロセスのみ操作、対象確認必須 | `NOT_RUN` |

承認がないことを実装不能と混同しない。mock・契約・運用準備は先に完成させる（`FINAL_ACCEPTANCE.md`）。

## 8. 未解決事項・リスク・NOT_RUN 一覧

### 未解決（UNRESOLVED）
- A15 の live 証拠（partial のまま）。
- M1 / M2 の deferred 項目。
- ライセンス未確定: lclm（NOASSERTION）、rtk（BUSL 併用）。
- 公開ライセンス未選択。
- 多重比較補正と最終 test split の自動独立再確認（`VALIDATION.md` の残存制限）。
- external billing 照合 API、詳細 model/tool provenance、artifact store（未実装）。

### リスク
- 評価器攻略・過適合（プロンプト最適化はベンチマーク過適合を検査する）。
- モデルルーターの低品質寄り（品質下限をハード制約に）。
- OSS 上流の版更新による契約崩れ（契約試験と snapshot を更新し失敗版を停止）。
- 同時探索時の共有 active 構成の編集（親候補を固定し別候補として実行）。

### NOT_RUN（未実行）
- 実 API 呼出し、credential 使用、GPU、Docker、モデル download、live training。
- 既存 process の停止・再起動。
- コンテキスト圧縮候補のすべて（rtk/headroom/tare/context-compress は build 失敗、他は fixture 未整備）。
- O01–O08 の live 実証、P01–P15 の運用検証。

### 完了と誤認しやすい項目（明示）
- Optuna I4 / Opik I2 は offline/loopback であり、live 実接続ではない。
- fake E2E・mock HTTP・fake client 契約の PASS は実接続を意味しない。
- 41項目 98.78% は local scope の集計であり、プロジェクト全体の完了ではない。

---
本書は計画であり、いかなる完了も宣言しない。各項目の完了は上記の証拠と承認ゲートを満たした時点で初めて判定する。