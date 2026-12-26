# モデルと状態契約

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
