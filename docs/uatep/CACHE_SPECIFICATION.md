# CACHE_SPECIFICATION (UTEP v1.0)

Requirement anchors: UTEP-R-OP-01. KPI-03 (dedup), KPI-06 (eligible hit rate).

## 1. Cache key (SHA-bound)

`cache_key = sha256(tool_version_hash || normalized_command || env_hash || cwd_hash)`

- tool_version_hash binds the resolved tool version (registry probe) — a tool upgrade invalidates keys.
- env_hash: allowlisted env subset only (secrets excluded; redaction class per NFR-05).
- Mutating/non-eligible classes are never cached (`eligible_only=1` enforced at index level).

## 2. Correctness rules

1. Cache stores (exit_code, output_hash, raw_output_path, latency baseline) of a *successful, eligible* run; failures are never cached as success.
2. Replay evidence records `cache_hit=true` with original session reference — evidence coverage stays 100% (KPI-02).
3. Invalidation: TTL per task class (policy doc); registry version change ⇒ class-wide invalidation; explicit `cache bust` requires approval for critical classes.
4. Cache poisoning defense: key includes tool version hash; a stored result is re-verified (output_hash match) on replay for correctness-critical classes.

## 3. Incremental test selection (design)

- Candidate: test-selection by dependency/file graph (pytest collection + git diff scope). Marked as candidate only; adoption requires BenchmarkRecord with negative control (stale-selection test: a change outside selected scope that breaks an unselected test must be caught by a periodic full run).

## 4. Negative controls (required tests)

- Same command, different tool version ⇒ miss. Mutating class ⇒ never eligible. Failed run ⇒ not cached. Replayed critical-class result ⇒ hash re-verified.