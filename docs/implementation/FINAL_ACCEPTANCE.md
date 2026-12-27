# OSS統合・実運用準備の完了基準

## 100%の定義

本書は目標と受入条件であり、現在の達成を宣言するものではない。100%とは、固定した対象release・OSS版・モデル・環境で、以下の全必須条件の証拠が揃った状態を指す。将来の全環境で障害が起きないという保証ではない。

OSS統合と実運用準備を別集計する。各条件はPASS/FAIL/BLOCKED/NOT_RUNで記録し、skipをPASSに数えない。進捗は検証済み必須条件数÷全必須条件数。追加要件は分母と版を更新する。未実施や資源不足を勝手に対象外へ移して100%にしない。

## OSS統合の対象

| ID | 対象 | 最終的に実証する動作 |
|---|---|---|
| O01 | Strands Evals | 固定版で設定候補生成→task実行→独立評価→再開 |
| O02 | Opik/Agent Optimizer | self-host観測の保存・再取得、optimizer候補変換、障害時の切離し |
| O03 | AutoHarness | 隔離workspaceで変更生成→許可差分抽出→独立評価 |
| O04 | Airbnb AHO | 固定benchmark bridgeでprompt/middleware候補を比較 |
| O05 | Harness² | propose/probe/compose→完全構成export→合成後の再評価 |
| O06 | Agent Lightning | rollout→小規模学習job→checkpoint登録→独立評価と復旧 |
| O07 | Cisco FAPO | 実chainの候補生成→完全chain評価→候補export |
| O08 | Optuna | 実パッケージのask/tell→永続化→再開→最良候補の独立再評価 |

O06の学習は従来MVP対象外だが、全統合releaseの完了対象に追加する。GPU、学習dataset、費用・実行許可が未取得ならBLOCKEDとする。他の独立作業は継続する。

## 各OSS共通チェック（O01–O08すべてに適用）

| ID | 必須条件 |
|---|---|
| C01 | 公式URL、固定commit/tag、取得hash、license、第三者条件、対応runtimeを記録 |
| C02 | optional依存または隔離環境で再現可能に導入、lockfileを保持 |
| C03 | 実SDK/CLIを呼び出し、実際の出力を共通DTOへ変換 |
| C04 | capability拒否、取消、timeout、異常出力、非ゼロexitを検証 |
| C05 | 生成・reflection・judge・retry・local computeの費用を追跡、不明を保留 |
| C06 | 外部環境なしの契約試験と、実パッケージoffline試験が成功 |
| C07 | 許可済み実接続smokeでtask・環境・設定hashと結果を保存 |
| C08 | 独立verifier、品質と費用gate、昇格・拒否・復旧を実証 |
| C09 | crash再開、重複課金防止、照合待ちを実証 |
| C10 | CLI再現コマンド、必要資源、既知制限、上流更新時の契約試験を文書化 |

汎用CLI adapterだけでO03/O04/O05/O07のC03を合格にしない。プロジェクト固有の設定・出力変換を固定版で確認する。未知のAPI名やCLI引数を推測で記述しない。

## 実運用準備の必須条件

| ID | 検証対象・証拠 |
|---|---|
| P01 | 固定環境からのclean install、設定検証、起動・停止・更新の再現 |
| P02 | ローカルOpenAI互換モデルで非stream/対応時stream、tool call、usage、timeoutの契約試験 |
| P03 | 外部APIの許可済みsmoke。未許可なら未完了。秘密値を証跡へ含めない |
| P04 | Docker等の実隔離。mount・通信・資源・process権限の境界と脱出防止設定を検証 |
| P05 | 実開発taskで必須test/lint/typecheckと成果物を独立検証 |
| P06 | train/validation/test分離、事前固定の非劣性幅・信頼水準・必要標本数・選択バイアス対策 |
| P07 | 実測usageと予算の整合、同時予約、超過settlement、未知請求の照合 |
| P08 | 各永続化境界でfault injection、DB backup/restore、migration互換 |
| P09 | 自動昇格・回帰検知・rollbackを実モデルで実証し、復旧時間を計測 |
| P10 | 重複request、モデル切替、上流停止、telemetry停止、disk不足を検証 |
| P11 | 認証、権限、redaction、外部送信範囲、依存license・脆弱性結果を確認 |
| P12 | 固定負荷のsoak試験。例: 24時間または100実task。上限・負荷・合否を実行前に固定 |
| P13 | 監視、アラート、停止手順、担当、照合・復旧runbookを試行 |
| P14 | 必須CI成功、実OSS jobで意図しないskipなし、release manifestと再現情報を保存 |
| P15 | H01–H16それぞれでexecutorが設定を適用し、探索と評価が実際に行われた証拠 |

## 証拠とrelease判定

各証拠はrequirement ID、commit、adapter/version、環境digest、model、dataset/split版、開始終了、コマンド、exit code、集計結果、artifact digest、制限を持つ。大量の生traceは外部artifact storeに置き、redactした参照と集計を版管理する。

必須live項目の未許可・未計測・skipがある間はreleaseはexperimental。全必須条件がPASSになった時だけ検証した環境についてoperationally verifiedとする。実機証跡なしのチェックリスト埋め、テスト数だけの完成率、手動成功statusの偽装は禁止。

## 実装順と関連PR

1. PR #5の仕様とPR #6の実装を確認し、必要なCI成功後に統合する。本書の追加はそのPRを自動mergeしない。
2. Opik/Optunaの未導入によるskipを隔離環境で解消する。offline成功とlive成功を区別する。
3. O01/O08の探索、O02の観測、P02/P04/P05を一本の実行経路として完成させる。
4. O05→O03/O04→O07を個別adapterで検証し、同一条件で比較する。
5. O06を別学習環境で検証し、学習と推論の予算・artifactを分離する。
6. P01–P15の不足を埋め、全チェックの証拠レビューを行う。

## 次の実装モデルへの指示

本書のO/C/PとH/A/Rを既存COMPLETION_MATRIXへ統合する。実装済み、offline検証済み、live検証済みを分離する。可逆的実装とoffline検証は継続実行する。外部課金、GPU長時間実行、モデルdownload、学習dataset取得は必要資源と上限を示して許可を取得する。許可がないことを実装不能と混同せず、mock・契約・運用準備を先に完成させる。
