# ADR_POLICY (UTEP v1.0)

Status: DESIGN_ONLY.

1. Format: repo `docs/adr/` convention (template per existing ADRs); UTEP ADRs numbered `UTEP-ADR-NN` and stored in this directory or `docs/adr/` with cross-link.
2. When required: any decision that changes a contract, adds/removes a gate, alters a KPI definition, or resolves an open question in DECISION_REGISTER.md.
3. Content: context, decision, consequences, alternatives considered, affected requirement IDs.
4. Register: DECISION_REGISTER.md indexes all ADRs + spec-level decisions with status (proposed/accepted/superseded).
5. Superseded ADRs are kept (never deleted); status flip only.

## Seed decisions (this package)

| ID | Decision | Status |
|---|---|---|
| UTEP-ADR-01 | Enforcement via single execution entrypoint + hooks, not prompts | accepted (spec) |
| UTEP-ADR-02 | SQLite + append-only file evidence, no new DB server | accepted (spec) |
| UTEP-ADR-03 | Compression never removes exit/error semantics | accepted (spec) |
| UTEP-ADR-04 | Spec work in isolated worktree; canonical dirty checkout untouched | accepted (execution) |
| UTEP-ADR-05 | OpenCode integration marked unverified pending official mechanism research + binary presence | accepted (spec) |