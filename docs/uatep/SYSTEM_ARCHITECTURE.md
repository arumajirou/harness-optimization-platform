# SYSTEM_ARCHITECTURE (UTEP v1.0)

Status: DESIGN_ONLY. C4 diagrams in C4_ARCHITECTURE.md; metamodel in MODEL_DRIVEN_DESIGN.md; data in DATA_MODEL.md.

## Layers (repo convention: domain independent of SDKs/persistence)

```
interfaces/    cli, http-loopback, agent-hook-receivers
application/   routing service, execution orchestration, benchmark service
domain/        aggregates, invariants, events, repository interfaces
infrastructure/ sqlite repos, fs evidence store, process supervisor, compression adapters
integrations/  opencode/hermes/codex adapters (anti-corruption)
bootstrap/     wiring, config load, policy load
```

## Runtime components

1. **Registry Prober** — scheduled/on-demand executable discovery + capability probes; writes hash-stamped registry.
2. **Router** — deterministic selection service; emits DecisionTraces.
3. **Policy Engine** — allow/deny/approval evaluation; fail-closed; consumes approval artifacts.
4. **Supervisor** — spawns in new process groups; deadline killpg; zero-surviving-children verification (pattern proven in repo commit f01b4f4).
5. **Evidence Writer** — atomic append-only hash-chained records; redaction before persist.
6. **Cache Index** — SHA-bound keys (tool version hash + command + env hash + cwd hash); eligible-only hits.
7. **DAG Scheduler** — acyclic task graphs, bounded workers, single-writer for mutating classes.
8. **Compression Adapters** — RTK/TRS wrappers; raw output retained for verification-critical classes.
9. **Benchmark Harness** — reps/median/variance/negative controls; KPI register updates.
10. **Independent Verifier** — re-verifies sampled PASS records; failure ⇒ false-success incident (KPI-07).

## Key flows

- **Governed execution**: Agent hook → CommandRequest → Route (DecisionTrace) → Policy → Spawn (process group) → Result → Evidence append → optional Cache index.
- **Timeout**: deadline → killpg → zero-children check → Evidence(timeout) → bounded retry decision.
- **Registry refresh**: probe sweep → new registry hash → Routing rejects old snapshot.

## Non-negotiables (inherited + UTEP)

- No paid calls, no model downloads, no GPU use in this work; GPU concurrency max 1 when active; CPU concurrency max 8; repo writers max 1.
- Never weaken evaluators, quality floors, operator policies.
- Fail-closed gates; INCONCLUSIVE on insufficient evidence.