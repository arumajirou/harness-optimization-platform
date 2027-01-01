# CACHE_AUDIT_V11 — cache identity & invalidation audit (Phase 6)

Recursive audit of CACHE_SPECIFICATION.md against mission §8. Verdict: spec covered command identity + input hashes; **missing** components now added to the spec (Phase 11 repair): executable SHA256, tool version, dependency hashes, environment fingerprint (selected vars), working directory, stdin hash, execution options, runtime version, platform identity, side-effect classification.

## Non-cacheable classes (explicit deny list, enforced pre-execution)

security scans (gitleaks/cargo-deny/cargo-audit), git mutations, deployment, model execution, external API mutations, time-sensitive operations, non-deterministic execution. Rationale: caching these converts a verification step into a stale-assertion vector.

## Invalidation & poisoning controls

- Key = hash chain of all identity components above; any mismatch → miss (fail-open to execution, never fail-open to cached success).
- Negative results cached only with explicit `negative: true` marker + TTL.
- Poisoning prevention: write-through atomic tmp+fsync+os.replace (aligns with `modules/pipeline/telemetry.py` convention); readers reject partial writes.
- Negative control test required: same command, changed env var → must miss.

## Performance evidence policy

sccache 1-hit/1-miss single experiment = historical anecdote only; no generalization. pytest serial 52.39 s vs xdist-4 14.15 s (660 passed/2 skipped, ≈3.70x) = historical measurement, labeled as such; future claims require reproduction per PERFORMANCE_ENGINEERING.md (≥3 reps, median+variance, fixed SHA, negative controls).