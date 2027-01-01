# BOUNDED_CONTEXTS (UTEP v1.0)

Status: DESIGN_ONLY.

| Context | Core domain objects | Language boundary |
|---|---|---|
| Registry | Tool, Capability, VersionProbe, CollisionReport | "verified capability" has registry meaning only |
| Routing | CommandRequest, DecisionTrace, FallbackPlan | task classes defined here; agents translate into them |
| Execution | ExecutionSession, PolicyVerdict, ResourceBudget, ExecutionResult | policy verdict vocabulary; process-group semantics |
| Evidence | EvidenceRecord, ChainHead, RedactionPolicy | hash-chain terms; redaction classes |
| Optimization | BenchmarkRecord, VerificationResult, OptimizationCampaign | KPI terms; INCONCLUSIVE rule inherited |
| Integration (adapters) | AgentHookPayload (anti-corruption) | agent-specific vocabularies contained here |

## Rules

1. Adapters (Integration context) are the only place agent vocabulary appears.
2. Evidence and Optimization are read-mostly; only Evidence context appends.
3. No context imports another's persistence; communication is via domain events and repository interfaces.
4. Registry staleness propagates: Routing must reject a stale registry snapshot (invariant I-DIS-2).