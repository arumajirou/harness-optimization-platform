# 追加モデル設計　探索履歴と受入証拠

[DDDの境界](FOLLOWUP_DDD.md) から実装するモデル案。既存の [MDD](MDD.md) と [試験一覧](../implementation/FOLLOWUP_TDD.md) を併用する。以下は追加予定の論理モデルであり、既存のテーブル名や提供済みCLIを示すものではない。

## 1. データ契約

全レコードにschema_version、安定したID、作成日時UTCを付ける。金額は整数micro-USD。名前・列の追加は移行前にADRで確定し、DTOからschemaを生成して互換性を試験する。

| 提案モデル | 必須データ | 制約 |
|---|---|---|
| StudyBinding | experiment_id, optimizer_id, storage_ref, study_name, search_digest, sdk_version, revision | 実験と探索器の組が一意。保存先と名前の組も一意。接続文字列の秘密値は保存しない |
| TrialBinding | binding_id, request_id, upstream_number, proposal_hash, candidate_hash, trial_id, state | 要求IDはbinding内で一意。上流番号は割当後一意。実行前に完全構成と対応付ける |
| FeedbackIntent | binding_id, upstream_number, report_id, outcome, value, payload_digest, state, revision | 1つの上流trialにつき終端通知は1件。値なしの失敗と数値0を分離 |
| ComparisonPlan | baseline_hash, task_set_digest, train_digest, validation_digest, holdout_digest, verifier_digest, policy_digest, selection_rule, sample_plan | 最初の提案前に固定。課題ID・版の重複検査を実施。最終確認の使用履歴を保存 |
| ExecutionPermit | operation, target_ref, model_revision, scope_digest, max_calls, max_cost, expiry, approval_ref | 許可対象と実行先が完全一致。資格情報は別の参照。対象外・期限切れなら呼出し前に拒否 |
| EvidenceRef | artifact_id, relative_key, digest, kind, commit, environment_digest, started_at, ended_at, exit_code, counts, limitations | 許可された保管先から取得。対象に応じてSDK、モデル、split、設定、検証器、再現コマンドを必須化 |
| AcceptanceCheck | release_id, requirement_id, adapter_id, scope, status, evidence_ids, reason | 同一release・要件・製品・範囲の組は一意。C条件は製品ID必須。PASSには検証できる証拠が必要 |

探索仕様は探索空間、方向、基準構成、課題版、設定版を既存の正規化方式でdigest化する。キー順の変更は同一、意味の変更は別実験として扱う。保存先を移した場合は照合記録を残す。永続化を要求しない一時実行は再開可能と表示しない。

## 2. 外部処理と再開の順序

| ローカルに残る状態 | 再開時の確認 | 遷移・副作用 |
|---|---|---|
| 新規 | 一意制約で作成権を確保 | 名前と仕様を先に記録し、所有が確認できるStudyを作成 |
| 作成中 | 同名の上流記録と実験・仕様が一致 | 対応を確定。不明なら照合待ち。確定済みStudyが消失したら新規作成しない |
| ASK_PENDING | 上流要求との対応が一意か | 一意なら提案を復元。ask直後で外部ID未保存なら孤立trialの有無を調べ、特定不能なら保留 |
| PROPOSED | 完全構成、予約、実行intentを照合 | 未実行を確認してから実行。既存intentの受理不明は既存の照合経路へ |
| TELL_PENDING | 上流の試行番号・状態・値と確定報告が一致するか | 一致済みならTOLD。未確定で未送信が明らかな場合のみ所有者が通知。矛盾はRECONCILE |
| TOLD | 最良trialに対応する完全構成と費用を取得 | 新しい評価IDで独立確認。再開時は同じ確認要求を再利用 |
| RECONCILE | 照合証拠と操作履歴を追加 | 確認できた境界から再開。未解決なら予約保持・昇格禁止 |

この状態は既存Trialの実行状態と別に管理する。更新は期待revisionで競合を検出する。SDKオブジェクトを永続化しない。採用時は評価済みhash・評価ID・policy版・期待generationを照合し、同時昇格の敗者は再読込する。

## 3. 受入の集計契約

- [現台帳](../../catalog/acceptance_ledger.yaml) の83行をv1として読み取れるようにする。v1のrelease 8/33は履歴値として保持し、新集計と混ぜない。
- v2は [最終受入基準](../implementation/FINAL_ACCEPTANCE.md) のO単体8件、製品別C条件80件、P条件15件を別表示する。RHAとOSS段階は補助表示。P15の内訳はH01〜H16の16行で、各行に提案、挙動、独立評価、採否を要求する。
- 各C条件は8製品が揃って初めて全体合格。例としてO02、O08だけC06を満たせば2/8。欠損行を分母から除かない。状態はPASS、FAIL、BLOCKED、NOT_RUNの4値。明示的失敗はFAIL、資源待ちはBLOCKED、未試行や根拠不足はNOT_RUNとし理由を返す。
- 旧PASSは原記録を保持し、範囲・版・digest照合後のみ新しい判定に使う。退避ログは明示した保管先と復元表で解決する。同名ファイルの自動採用は禁止。欠落・重複・改変を診断し、必須条件が一つでも未達ならexperimental。
- CLIは明示された台帳を優先し、未指定ならパッケージに同梱した版を解決する。明示パスの失敗を既定値で隠さない。表示の正常終了とリリース可否を区別し、厳格検査では未達を非ゼロで返す。

## 4. 移行と復旧

移行前にバックアップを取り、対応表と一意制約を追加する。旧DBで欠けたreservation_id・environment_revisionを推測で埋めない。対応先不明の旧試行は読取可能・自動再送不可とする。移行を二度行っても既存件数・残高・世代を保つ。失敗時は書込みを止め、復元後にバックアップ以降の外部請求と上流trialを照合してから再開する。旧版への切戻し時にも照合記録を保持する。
