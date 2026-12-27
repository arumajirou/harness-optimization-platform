# モデルと状態契約

## OSS統合向け追加モデル（実装目標）

| モデル | 必須フィールド・検証 |
|---|---|
| AdapterDescriptor | id、source_url、固定revision、license検証状態、capabilities、integration_stage |
| HarnessConfig | schema_version、parent_hash、surface別設定、policy参照、artifact digest |
| ExecutionIntent | run/trial/attempt、予約ID、idempotency_key、設定hash、dispatch状態 |
| EvidenceManifest | task ID/版、split、環境digest、verifier版、成果物digest、成功判定、実行hash |
| CostObservation | category、MEASURED/NOT_APPLICABLE/UNKNOWN、integer micro-USD、根拠参照 |
| PromotionEvidence | 完全構成hash、評価ID、policy版、split版、比較baseline、期待generation |

MEASUREDは非負額必須、N/Aは明示理由を持ち金額なし、UNKNOWNは合計確定不可。未配賦の総額はcategoryへ仮配賦せず別フィールドに保持する。JSON欠落はunknownまたはvalidation errorでありN/Aにはしない。

## 状態遷移の補足

dispatch前の確定失敗はSTART_FAILED、受理・課金不明はEXECUTION_UNCERTAIN/BILLING_UNCERTAINとして照合待ちにする。照合状態は試行の成功失敗と別軸で管理する。再試行はattemptを増やし、以前の請求状態を消さない。

候補のimmutable版とdeployment状態を分離する。同じ候補の評価は複数存在できるが、採用は証拠と世代を固定する。rolled-back候補の古い合格証拠を再利用しない。

## モデル生成・互換性

DTOから公開schemaを生成する。adapter入力はschema検証→能力確認→予算確認の順とする。snapshot round-tripで欠落値、enum、不変性を検査する。migrationは版管理し、過去の曖昧な費用を測定済みに変換しない。現行コードとモデル差分をADRに記録してから移行する。

## データモデル

全レコードはschema_version、ID、UTC timestampを持つ。費用は浮動小数点でなくDecimalまたは整数micro-USD。シークレットは参照名のみ保存する。

```text
TaskSnapshot: task_id, revision, split, input_ref, verifier_ref, environment_digest
HarnessVersion: version_id, parent_id, content_hash, model_ref, prompt_ref,
  reasoning_policy, retry_policy, context_policy, tool_allowlist, verification_policy
Experiment: experiment_id, baseline_hash, search_space, quality_policy,
  cost_policy, budget_limit, seed, dataset_revision, evaluator_revision
Trial: trial_id, experiment_id, candidate_hash, task_revision, attempt,
  idempotency_key, status, reserved_cost, actual_cost, result_ref
EvaluationReport: report_id, trial_ids, quality_metrics, cost_metrics,
  uncertainty, gate_status, reasons, evaluator_revision
Deployment: deployment_id, active_hash, previous_hash, generation
```

## 試行状態

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> RESERVED
    RESERVED --> RUNNING
    RUNNING --> SUCCEEDED
    RUNNING --> FAILED
    RUNNING --> TIMED_OUT
    RESERVED --> CANCELLED
    PENDING --> CANCELLED
```

再試行は同じ終端レコードを戻さず新しいattemptを作る。APIタイムアウトで課金状態が不明ならUNKNOWN_COSTとして予算を保守的に確保し、照合まで再送しない。

## 昇格モデル

DRAFT → EVALUATING → ELIGIBLE / REJECTED / INCONCLUSIVE。
ELIGIBLE → ACTIVEはゲート結果と期待generationを必須にする。ACTIVE → ROLLED_BACKは安定版参照への原子的切替。過去版は削除しない。

## API案

CLI: experiment create/run/resume/status、candidate show、evaluation compare、deployment promote/rollback。
Optimizer.askはCandidateProposalを返し、tellは確定評価のみ受け取る。GateResultはPASS/FAIL/INCONCLUSIVEと理由コードを返す。JSON Schemaをモデルから生成しCIで互換性を検査する。
