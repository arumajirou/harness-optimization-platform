# 追加実装のテスト駆動開発

[全体計画](FOLLOWUP_PLAN.md) ・ [DDD](../architecture/FOLLOWUP_DDD.md) ・ [モデルと状態遷移](../architecture/FOLLOWUP_MDD.md) ・ [既存試験契約](TDD.md)

## 各Issueの進め方

1. 現在のブランチと差分を確認する。下のパスは追加・拡張案。既存の同等テストがあれば再利用する。
2. まず最小の例で欠けている振る舞いを実証する。例外名や文字列の一致だけでなく、永続化された件数、外部呼出し回数、残高、世代などの事後条件を確認する。環境不備はRedと区別する。
3. 実装を最小限にしてGreenを確認し、境界を整理する。異常系、再開、同時実行、既存のfake E2Eと対象SDK契約を再検証する。
4. 既存動作が既に合格するケースは回帰試験として記録する。必須のskip、実行不能、証拠の欠落は完了に含めない。対象commit、再現手順、期待値と実測値、未達を記録する。

## 最初の再現例

F01では一時SQLiteと固定版Optunaを使う。プロセスAで実験Eを実行し、既存の実SDKで1件を確定して終了する。プロセスBでは同じ設定を通常のbootstrap経由で読み、提案を要求する前にSDKの公開読取APIでStudy数とtrial数を確認する。既存E2Eのresumedフラグだけでは検出できない。比較用に別の実験ID、変更した探索空間、対応するStudyの欠落も用意する。標準環境のfake試験と実SDK jobを分ける。

## F01 Optunaの探索履歴を再起動後も引き継ぐ

Optimization ／ R08 O08 C09 ／ 先行 なし
対象案 `tests/integration/test_optuna_resume.py`

- **Given / When**　同じ実験・保存先で1試行を確定し、新プロセスで再構築する。
- **Then**　Studyは1個、既存trialは1件、次の番号は増加。再開だけではask・モデル呼出し・精算は増えない。
- **反例**　探索空間不一致や削除済みStudyで新規作成に逃げない。別実験は分離し、同時初期化も同じ識別子に収束。
- **証拠**　Optuna固定版と一時SQLiteで両プロセスのStudy名・trial番号・呼出し数を比較。

## F02 未確定のask/tellを照合し最良候補を独立再評価する

Optimization ／ R04 R06 R08 O08 A07 A09 ／ 先行 F01
対象案 `tests/integration/test_optuna_reconciliation.py`

- **Given / When**　ask後、tell直後、採用前の各境界で停止し、同じ実験を再開する。
- **Then**　確定結果を再利用し、最良trialに結び付いた完全構成を別評価IDで検証。最終ゲート合格と世代一致時だけ昇格。
- **反例**　未対応のtrial、費用不明、結果不一致は照合待ち。最終評価に失敗した探索1位を昇格させない。
- **証拠**　障害点別のask・tell・請求・評価回数と昇格前後のhashを保存。

## F03 受入台帳をOSS別80条件に分け、証拠とCLIの参照先を検証する

Operations ／ R10 C01–C10 P14 ／ 先行 なし
対象案 `tests/unit/interfaces/test_acceptance_status.py`

- **Given / When**　OptunaとOpikだけC06が成功した台帳を、リポジトリ外とインストール済みCLIで集計する。
- **Then**　O01〜O08とC01〜C10の80組を一意に列挙し、C06は2/8。旧83行の読込と新しい集計を区別。
- **反例**　5参照の退避ログ、欠落、改変、重複、版違いを検出。確認できない旧PASSを新集計へ継承しない。
- **証拠**　旧→新の件数差、証拠検査結果、別cwdからのCLI出力を保存。

## F04 ロックに基づくCIと独立したlint・型検査を整備する

Execution ／ R03 P01 P05 P14 ／ 先行 なし
対象案 `tests/integration/test_development_verifier.py`

- **Given / When**　クリーンな環境で通常jobと固定版OSS jobを実行する。
- **Then**　uv.lockを変更せず導入。実開発課題に対しpytest・Ruff・型検査・成果物照合を独立実行し、各終了値を保存。
- **反例**　壊れた成果物、lint違反、型違反、必須SDKのskip、ロックずれで該当jobを失敗させる。
- **証拠**　Python版、lock digest、検査別の正常・異常結果、必須skipゼロを記録。

## F05 予約・精算・容量不足・旧DB復元の障害試験を追加する

Experiment ／ R05 R07 R09 A07 A11 P07 P08 P10 ／ 先行 なし
対象案 `tests/integration/test_accounting_faults.py`

- **Given / When**　一時DBで予約、dispatch、精算、障害、再開を並べ替え、容量上限にも到達させる。
- **Then**　二重精算なし。不明請求は保持し、超過額を記録して新規実行を抑止。復元後の行・世代・整合性を維持。
- **反例**　SQLITE_FULL発生時に途中状態で昇格しない。旧2列欠落DBの再読込、並行予約、古いバックアップも検証。
- **証拠**　Hypothesisの最小失敗列、障害点表、整合性検査と回復後の残高を保存。

## F06 最終保留データで選択バイアスと再評価の境界を検証する

Evaluation ／ R04 A08 A12 P06 ／ 先行 なし
対象案 `tests/integration/test_holdout_confirmation.py`

- **Given / When**　探索を繰り返し、検証集合で1位となるが最終集合で劣る候補を選ぶ。
- **Then**　事前固定したsplit・標本設計・比較計画を照合し、選択後に独立評価。未達候補は昇格不可。
- **反例**　データ重複、最終集合の再利用、標本不足、分散ゼロの適用限界、探索器への最終結果漏洩を検査。
- **証拠**　分割digest、比較計画、参照値との誤差、最終評価回数を記録。隠しデータは保存しない。

## F07 依存監査・ライセンス・認証と送信範囲の証跡を整備する

Operations ／ R10 H16 P11 ／ 先行 F04
対象案 `tests/integration/test_release_audit.py`

- **Given / When**　同一lockから全extraのSBOMを出力し、固定の監査データと照合する。
- **Then**　依存版・ライセンス・監査DB日時・結果を結び、権限別の送信許可と秘匿処理も検証。
- **反例**　DB欠落・期限切れは未判定。模擬検出と権限外送信の拒否を確認し、秘密値を出力しない。
- **証拠**　SBOM digest、監査結果と制限、権限別テストを保存。ネットワーク照合はG7。

## F08 Strands Evalsの実SDKで候補生成から再開まで検証する

Optimization ／ R02 O01 C01–C10 ／ 先行 F03
対象案 `tests/contract/integrations/test_strands_sdk.py`

- **Given / When**　固定したStrands Evalsと小さな課題を専用環境で実行する。
- **Then**　実出力を完全構成へ変換し、実行・独立評価・再開を追跡する。
- **反例**　未対応能力、費用不明、保護設定の変更、異常出力を拒否し、実接続証拠とoffline証拠を区別。
- **証拠**　固定版、入力・出力のdigest、再開時のtrialと費用、製品別C条件を保存。

## F09 Opikの観測とAgent Optimizerの提案を別経路で統合する

Optimization ／ R05 R10 O02 A10 C01–C10 ／ 先行 F03
対象案 `tests/contract/integrations/test_opik_optimizer.py`

- **Given / When**　固定版のopik-optimizerで候補を作り、Opikの保存・再取得を検査する。
- **Then**　提案を標準DTOに変換し、生成・評価の費用を分離。許可済みself-hostで同一イベントを再取得。
- **反例**　観測停止や重複配信で業務DBを変えない。optimizer停止時は候補を捏造せず、送信内容を秘匿。
- **証拠**　SDK別の版、候補hash、イベントID、障害時の業務状態を記録。実接続は該当ゲート適用。

## F10 モデル実行経路の許可判定、usage、切替と停止を検証する

Execution ／ R01 A06 A15 P02 P03 P07 P10 ／ 先行 F05
対象案 `tests/contract/integrations/test_model_execution_policy.py`

- **Given / When**　模擬HTTPで通常応答、対応時のstream、tool call、usage、timeout、モデル切替を実行する。
- **Then**　既定のCLI制限を維持。専用の許可済み経路のみ実接続し、モデル別の費用・要求IDと停止理由を保存。
- **反例**　許可失効、予算不足、送信先不一致は通信0件。受理不明の要求を別モデルへ再送しない。
- **証拠**　模擬・実ローカル・外部の結果を分離。G1/G2/G5等の該当条件と費用を記録。

## F11 隔離した開発課題で16要素の探索・適用・評価を実証する

Execution ／ R02 R03 H01–H16 P04 P05 P15 ／ 先行 F04
対象案 `tests/e2e/test_harness_surface_matrix.py`

- **Given / When**　固定課題で各要素を個別に変更し、実行前後の差と検証器の観測を比較する。
- **Then**　16行ごとに提案、実際の挙動、独立評価、採否を対応付ける。隔離環境のmount・通信・CPU・メモリ・権限を検証。
- **反例**　設定キーを保存しただけの行は不合格。許可外差分、必須検査無効化、隔離失敗時は停止。
- **証拠**　16行の証拠表と隔離設定digestを保存。実コンテナはG4。

## F12 Harness²の合成候補を完全構成に戻して再評価する

Optimization ／ O05 A09 C01–C10 ／ 先行 F11
対象案 `tests/contract/integrations/test_harness2_bridge.py`

- **Given / When**　固定版でpropose・probe・composeを通し、合成前後の構成を取得する。
- **Then**　合成結果の完全構成を再importして同一hashを確認し、新しい評価を行う。
- **反例**　部分候補の点数流用、設定欠落、未計上のprobe費用があれば昇格不可。
- **証拠**　段階別費用、合成hash、独立評価ID、製品別C条件を保存。

## F13 AutoHarnessの変更提案を隔離し許可差分だけを評価する

Optimization ／ O03 A13 C01–C10 ／ 先行 F11
対象案 `tests/contract/integrations/test_autoharness_bridge.py`

- **Given / When**　隔離workspaceで固定版の変更提案を生成する。
- **Then**　許可された差分を不変候補へ変換し、クリーンな別環境で再現・評価する。
- **反例**　範囲外パス、検証器の変更、非ゼロ終了時に親版と評価基準を保持。
- **証拠**　差分digest、適用範囲、独立評価と取消時の復元証拠を保存。

## F14 Airbnb AHOの固定ベンチマークで候補を対比較する

Optimization ／ O04 R04 C01–C10 ／ 先行 F11
対象案 `tests/contract/integrations/test_aho_bridge.py`

- **Given / When**　同一benchmark版でpromptとmiddleware候補を生成する。
- **Then**　各候補を共通課題に対応付け、baselineとの品質差と総費用を記録。
- **反例**　課題欠落、環境差、上流スコアだけの入力は採用不可。
- **証拠**　benchmark版・課題対応表・対比較結果・製品別C条件を保存。

## F15 Cisco FAPOでchain全体の候補を出力し評価する

Optimization ／ O07 A04 A09 C01–C10 ／ 先行 F11
対象案 `tests/contract/integrations/test_fapo_bridge.py`

- **Given / When**　固定版で複数段のchain候補を作成し完全構成をexportする。
- **Then**　再取得時の順序と設定hashを照合し、全段の費用を含めて再評価する。
- **反例**　一部の段の欠落、資格情報の混入、部分スコアの流用を拒否。
- **証拠**　段別費用と全体の構成・評価digestを保存。秘密値は除外。

## F16 Agent Lightningの学習とcheckpoint復旧を独立検証する

Execution ／ O06 R07 C01–C10 ／ 先行 F05 F11
対象案 `tests/contract/integrations/test_lightning_training.py`

- **Given / When**　専用環境でrolloutから小規模学習、checkpoint登録、再開へ進む。
- **Then**　学習と推論を別予算で記録し、許可されたデータと成果物digestで再現・独立評価する。
- **反例**　学習中断、破損checkpoint、GPU予算不足で採用しない。重複jobを防ぐ。
- **証拠**　まずfake jobで復旧を確認。実学習はG3ほか該当ゲートとデータ許可、資源上限の証拠が必要。

## F17 実負荷・回帰復旧と全リリース条件を照合する

Operations ／ R06 R07 O01–O08 C01–C10 P01–P15 ／ 先行 F02 F06 F07 F08 F09 F10 F12 F13 F14 F15 F16
対象案 `tests/e2e/test_release_evidence.py`

- **Given / When**　固定releaseで実負荷計画、停止基準、担当と復旧目標を事前に記録して実行する。
- **Then**　実モデルの昇格・回帰・rollbackと復旧時間、実課題の件数、監視・連絡経路の試行結果を確認。
- **反例**　模擬負荷の代用、欠測、必須skip、世代競合、未承認項目があればexperimentalを維持。
- **証拠**　対象commitのCIとmanifest、全条件の検証結果、実負荷・復旧記録を結び、未達を列挙。

## 共通の判定

O01〜O08の各接続には [C01〜C10](FINAL_ACCEPTANCE.md) を個別適用する。固定版、導入再現性、実SDK変換、拒否・取消・timeout・異常終了、費用、offline契約、許可済みsmoke、独立評価と復旧、crash照合、再現手順を記録する。汎用クライアントだけで実SDK項目を閉じない。

F05は一時DBだけにmax_page_countを設定する。OSのディスクを埋めない。SQLITE_FULLとOS側の容量不足の結果を分離する。F06は事前固定した標本設計を使い、比較法や品質基準を探索で変更しない。F17は負荷と合否を実行前に確定し、完了した実課題数と評価内のペア数を別に記録する。
