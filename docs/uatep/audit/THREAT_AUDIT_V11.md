# THREAT_AUDIT_V11 — threat coverage audit (Phase 7)

Checked THREAT_MODEL.md + SECURITY_ARCHITECTURE.md against the mission §9 threat list. Coverage result:

| Threat | Covered in v1.0 spec? | v1.1 action |
|---|---|---|
| Prompt injection | partial (agent section) | strengthened: tool-output is untrusted data, never instruction (marker-scoped) |
| Command / shell argument injection | yes | kept; gateway argv (no shell) binding noted |
| Path traversal / symlink | partial | added realpath containment + symlink resolution before allowlist check |
| Env var leakage / secret exposure | yes | redaction reuse (`reasoning.memory._strip` convention) |
| Tool substitution / PATH spoofing / executable replacement | **missing** | added: absolute-path resolution + executable SHA256 pinning + `ast-grep` vs `sg` and rg-shadowing real examples (TOOL_INVENTORY) |
| Cache poisoning | partial | CACHE_AUDIT_V11 deny list + atomic writes |
| Race conditions / concurrent writers | yes (writer=1) | aligned with pipeline ResourceBudget |
| Process leakage / timeout / child termination | partial | killpg+reap+ProcessLookupError convention (pipeline execution) bound into spec |
| Retry loops | yes (2 fail/5 repair budget) | kept |
| Evidence tampering / partial writes / hash-chain | partial | append-only + hash chain + atomic tmp+fsync+replace made explicit |
| Privilege escalation / router bypass | partial | gateway single-entrypoint (ADR-01); bypass paths enumerated in AGENT_ENFORCEMENT_V11 |

Respect limits (mission §9): CPU≤8, GPU exclusive ≤1, writer ≤1, fixed SHA provenance, approval gates, rollback, process cleanup, audit logging — all consistent with existing repo policy (EXECUTION_POLICY.md, APPROVAL_GATES.md) and pipeline budgets. Enforceable controls + negative tests defined in TEST_STRATEGY.md §negative-controls; none executed here (documentation-only).