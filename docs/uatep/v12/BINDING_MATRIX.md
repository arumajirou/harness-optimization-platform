# BINDING_MATRIX — UATEP v1.2 Phase 3 existing-implementation reconciliation

Base: `origin/main` = `a46bac6` (merge PR #68). Feature branch: `feat/uatep-v12-autonomous-acceptance` (docs import commit `d28cabf`). Inspected 2027-01-01 JST, worktree `uatep-v12-20270101`.

| UATEP requirement | Existing module | Classification | Missing work | Test | Evidence |
|---|---|---|---|---|---|
| DAG scheduling, bounded workers, CPU/GPU/writer caps, starvation prevention, cancellation | `modules/pipeline/scheduler.py` (AS03) | EXISTS_AND_VERIFIED | none (reuse; do not duplicate) | tests for AS03 in suite | suite green on main |
| Tool allowlist enforcement, pre-execution refusal, process-group kill, recovery budgets | `modules/pipeline/execution.py` (AS04 `BoundedExecution`, `ExecutionRefused`) | EXISTS_BUT_NOT_INTEGRATED | wire into agent-facing enforcement path (router → BoundedExecution) | AS04 tests | docstring + suite |
| Process-group cleanup, checkpoint validation, evidence sidecars, executor allowlist | `modules/operations/supervisor.py` (v6.2) | EXISTS_AND_VERIFIED | none | supervisor tests | suite |
| Candidate registry + generation CAS + tool_allowlist in config | `modules/registry/domain.py` | EXISTS_BUT_NOT_INTEGRATED (config field only) | UATEP Tool Capability Registry is a DIFFERENT concept (executable discovery/versions/capabilities) — not a duplicate; new module required | new TDD slice T-V12-01 | this matrix |
| GPU lease / residency / exclusivity | `modules/operations/gpu_lease_store.py`, `model_residency.py` | EXISTS_AND_VERIFIED | none; GPU benchmark execution stays gated (NOT_RUN) | lease tests | suite |
| Reasoning budget / recovery / language guard | `modules/reasoning/*` | EXISTS_AND_VERIFIED | none | reasoning tests | suite |
| Model gateway (adapter revisions, syncplan) | `modules/model_gateway/*` | EXISTS_AND_VERIFIED | none | gateway tests | suite |
| Sandbox allowlist | `integrations/sandboxes/local.py`, `local_harness.py` | EXISTS_BUT_NOT_INTEGRATED | agent-adapter binding (Phase 6) | sandbox tests | suite |
| Context compression / experience memory | `integrations/context_compression/`, `integrations/experience_memory/` | EXISTS_BUT_NOT_ENFORCED | policy binding + KPI separation (token vs wall-clock) | compression tests | suite |
| Tool Capability Registry / prober (discovery, version verify, collisions) | — | MISSING | implement T-V12-01 | new | — |
| Command Router (task classify, rank, fallback, audit record) | — | MISSING | implement T-V12-02 | new | — |
| Execution evidence record (sha256-bound JSONL) | partial: supervisor sidecars | EXISTS_BUT_NOT_INTEGRATED | router-level evidence emission T-V12-03 | new | — |
| Agent enforcement adapters (OpenCode/Hermes/Codex hooks) | OpenCode binary ABSENT (v1.1 TOOL_INVENTORY) | BLOCKED (OpenCode live), MISSING (others) | Phase 6, gate: binary availability | — | audit/TOOL_INVENTORY.md |

Rule applied: no second implementation for differently-named existing features (scheduler/allowlist/supervisor reused); MISSING items are genuinely absent concepts.