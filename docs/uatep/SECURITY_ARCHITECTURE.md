# SECURITY_ARCHITECTURE (UTEP v1.0)

Anchors: UTEP-R-SEC-01/02, NFR-05/06/09. Threat model detail: THREAT_MODEL.md.

## 1. Execution sandbox & least privilege

- Governed executions run with restricted env (allowlist), workspace-scoped cwd, resource limits (EXECUTION_ENGINE §3).
- Privileged task classes require approval artifact (single-use, bound to request hash).
- No service restarts, no dependency installs, no GPU use without explicit operator approval (repository policy inherited).

## 2. Input validation & injection prevention

- Command construction: argv arrays, never string interpolation of untrusted input into a shell; shell classes require an explicit policy flag and are audit-highlighted (NFR-06).
- Path restrictions: workspace root confinement checks with resolved-path (symlink) comparison; traversal attempts rejected at gate.
- Env controls: allowlisted variables only; secret-pattern scan before persist (redaction, NFR-05).

## 3. Process & resource safety

- Process groups + killpg (zero surviving children); PGID tracked; orphan detection in supervisor.
- Resource limits per class; violation ⇒ kill + evidence.

## 4. Audit & integrity

- Append-only hash-chained evidence (NFR-12); chain verification is a scheduled gate; break ⇒ incident, affected records excluded from verification.
- Audit logs immutable to the engine; rotation is operator action with approval.

## 5. Gates (fail-closed)

Security gate failure stops the affected execution path (UTEP-R-SEC-02): gates = policy eval, approval, path confinement, injection check, redaction, chain integrity. Each gate names itself in evidence.

## 6. Hash verification & rollback

- Deliverable/evidence hashes recorded (SHA256SUMS convention from repo operations); rollback per RECOVERY_AND_ROLLBACK.md.

## 7. Supply chain

- No new dependencies without approval (policy); when added: lockfile commit + audit scan (cargo-audit-class / pip-audit-class per ecosystem) recorded as evidence.