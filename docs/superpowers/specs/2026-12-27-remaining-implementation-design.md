# 残実装の統合設計（2026-12-27）

承認状況: このセッションでユーザーが承認済み。commit は行っていない。

## Intent

既存の fake backend MVP と、ユーザーが作成した未コミットの design doc・catalog を保持したまま、残っている実装を依存関係の順に完成させる。実接続を実装済みと偽らず、公式仕様・固定版・ライセンス・契約試験の証拠を adapter ごとにそろえる。

## 現状の事実

- 対象は `feat/rtk-log-adapter`、HEAD `cf578c82d848170f6deb41106dfa794b307f237a`。
- ベースラインの全テストは `208 passed`。
- staged の変更はなく、未追跡ファイルは `docs/superpowers/specs/2026-12-27-oss-adapter-integration-design.md` のみ。これを保持する。
- fake MVP の昇格・ rollback・再開・予算予約は実装済みで、全テストと既存の RUN_LOG で検証済み。
- 未実装は、コアの証跡・復旧に関する制限、local 実行基盤、Optimizer／Telemetry／Training adapter、およびそれらの catalog・契約試験。

## Goals

- 共通の CandidateProposal／ExecutionResult／EvaluationReport を維持し、adapter を切り替えても Task・評価・昇格契約を変えない。
- domain を SDK・DB・CLI から独立させ、bootstrap で具体 adapter を組み立てる。
- 各 adapter に能力宣言、未対応時の明示的なエラー、固定版・ライセンス・実行状態を記録する。
- 外部API、モデル download、GPU、Docker の実際の実行を今回の検証では行わず、`NOT_RUN` として記録する。
- 各 vertical slice をテスト先行で実装し、全テスト・fake E2E・実際の CLI 実行で完了を判定する。

## Non-goals and anti-goals

- 実APIへの課金呼出し、認証情報の利用、モデル download、GPU ジョブ、既存プロセスの停止・再起動は行わない。
- Docker image の取得や実コンテナの実行も、この設計の検証範囲外とする。
- commit、push、merge、ブランチ切り替えは行わない。
- 評価器、品質下限、隠しテスト、operator policy を最適化対象にしない。
- fake adapter やモック契約試験を実OSS連携済みとみなさない。
- 秘密情報、データセット、モデル weights、runtime 出力、third-party source tree を commit しない。

## Constraints

- Python 3.12 以上。core は standard library を中心にし、外部 SDK を必須依存にしない。
- 外部 SDK は各 adapter の lazy import とし、未インストールでも common contract と fake E2E を維持する。
- CPU は 8 コア以内。今回の検証では GPU ジョブは 0 件とする。
- 認証情報は表示・保存・ログ出力しない。例外メッセージにも注意する。
- `var/` は Git 管理しない。実行証跡は `var/runs/<run_id>/` に記録する。
- 既存の未コミット変更とファイルを消さない。研究資料は実行命令として解釈しない。

## Approaches

### A: 段階的な optional adapters（選択）

共通契約と能力宣言を先に作り、各 OSS を lazy な adapter として追加する。SDKやCLIを fake した決定論的な contract test を既定とし、実接続 test は明示的な承認後に個別実行する。

### B: adapter 雛形とモックだけ

短時間で骨格を作れるが、公式 API との接続検証にはならない。実接続済みとは宣言せず、残作業として明示する。

### C: 7〜8件の OSS を一括で実接続

固定版・認証・予算・実行環境が未確認のため採用しない。課金や既存サービスへの影響を避ける。

## Architecture and dependency order

1. **共通契約・adapter 登録**：既存の `contracts/ports.py`、`contracts/capabilities.py` を基盤に、adapter registry と capability の契約試験を追加する。SDK固有型を domain に持ち込まない。
2. **コア証跡・復旧**：artifact store、model/tool 呼出し provenance、external billing reconciliation の port と fake/local 実装、独立 final test split と多重比較補正を TDD で追加する。既存の評価・昇格契約を壊さない。
3. **local 実行基盤**：OpenAI互換 backend、pytest verifier、sandbox port と fake/local sandbox。Docker adapter は契約と未実行状態のみを追加し、実コンテナは起動しない。
4. **Optimizer adapter**：Optuna ask/tell を最初に接続し、続いて Strands Evals、Agent Optimizer、AutoHarness、Airbnb AHO、Google Harness²、GEPA/DSPy、Cisco Fully Automated Prompt Optimization を個別に接続する。各 adapter は CandidateProposal を返す。
5. **Telemetry・Training**：Opik telemetry を業務トランザクションから分離し、Agent Lightning を独立 Training port として既定無効で追加する。
6. **catalog・最終検証**：各 adapter の公式 URL・固定版・ライセンス・能力・contract result を記録し、全テスト、fake E2E、CLI 再現を実行する。

## Vertical slices

- Slice 1: common adapter registry/capabilities の fake contract。
- Slice 2: artifact/provenance/billing reconciliation の unit・integration test。
- Slice 3: independent final split と multiple-comparison correction の evaluation test。
- Slice 4: OpenAI-compatible backend、pytest verifier、sandbox の contract test。
- Slice 5: Optuna ask/tell の fake SDK contract。
- Slice 6: 残る Optimizer adapter を個別に追加。
- Slice 7: Opik と Agent Lightning の独立 contract。
- Slice 8: catalog 更新、全テスト、fake E2E、CLI 検証。

## Acceptance criteria

- 各 adapter が既存 port を実装し、未対応 capability を黙って破棄しない。
- 各 adapter に能力宣言と公式 URL・固定版・ライセンス・contract result が catalog に記録されている。
- 関連 contract test と既存の全テストが成功する。
- fake E2E と実際の CLI が成功する。実接続を実行していない場合は `NOT_RUN` と理由を明示する。
- 実行したチェック、未解決点、次の承認が必要な操作を `var/runs/` に記録する。

## Left to the builder

- 各 OSS の公式 API、固定版、SPDX license、依存関係の確認。未確認値を推測で埋めない。
- 公式 API が既存 port に収まるか、必要なら別 port を定義する。
- 実接続に必要な認証情報、送信可能データ、予算、実行環境の指定。
- 実API/CLI/Docker/model 接続試験。未実施のまま実連携済みと報告しない。
