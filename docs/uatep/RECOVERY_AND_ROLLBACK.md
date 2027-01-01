# RECOVERY_AND_ROLLBACK (UTEP v1.0)

Anchors: SECURITY_ARCHITECTURE §6, DATA_MODEL retention.

## 1. Recovery checkpoints

- Checkpoint = (registry_hash, evidence_chain_head_seq, cache_index_snapshot_hash, policy_doc_hash, kpi_register_hash) written at phase boundaries and before risky operations.
- Resume rule: on restart, verify chain head + registry hash; mismatch ⇒ quarantine and operator review, never auto-overwrite (repo never-unlink lock protocol spirit).

## 2. Rollback

- Spec/doc artifacts: git revert on the docs branch (no force-push, no main edits).
- Runtime state: evidence is append-only — rollback means appending a compensating record, never deleting.
- Cache: class-wide invalidation is the rollback for poisoning (F-04); cache is disposable by design.
- Preference-table changes: revert via git + DECISION_REGISTER superseding entry.

## 3. Failure → recovery state mapping

```mermaid
stateDiagram-v2
  [*] --> healthy
  healthy --> degraded: gate failure / chain break suspected
  degraded --> quarantined: verification fails
  quarantined --> healthy: operator review + compensating record
  degraded --> healthy: auto-recovery (retry within budget)
```

## 4. Rules

1. Recovery never converts failed/uncertain runs into PASS (repo rule); outcome stays INCONCLUSIVE until independent re-verification.
2. Every recovery action appends evidence (who/what/why), keeping KPI-02 coverage at 100%.
3. Rollback procedures are tested as part of E2E (fault-injection layer, TEST_STRATEGY.md).