# COMMAND_ROUTER_SPECIFICATION (UTEP v1.0)

Requirement anchors: UTEP-R-RT-01/02/03. Determinism invariant I-RT-1; registry dependency I-DIS-2.

## 1. Inputs

`CommandRequest {task_class, command_hint?, args?, cwd, constraints{deadline_ms?, resource_class?}, agent_profile}`.

## 2. Algorithm (deterministic, pure)

1. Load registry snapshot; verify hash against current registry (stale ⇒ error, exit 6).
2. Filter candidates for task_class with `capability.probe_status=verified`.
3. If task_class is correctness-critical and preferred tool unverified ⇒ use fallback chain, never the unverified preferred tool (UTEP-R-RT-03).
4. Score: preference-table rank (primary), then availability, then resource fit (resource_class vs tool constraints). Tie-break: lexical order of absolute path — deterministic by construction.
5. Apply policy pre-check (denylist names ⇒ router refuses, distinct from execution denial).
6. Emit DecisionTrace: registry_snapshot_hash, candidates_considered (all, with scores), selected, fallback_reason (if any), tie-break applied.

## 3. Fallback behavior

- Fallback chains per TOOL_REGISTRY_SPECIFICATION.md §3.
- Generic fallback (`sh -c` passthrough) only when the policy class explicitly allows arbitrary commands; otherwise router returns "no verified tool" (exit 6-adjacent error, recorded).
- Fallback is always recorded; silent fallback is a contract violation.

## 4. Learning from benchmark evidence

- Preference table updates require: BenchmarkRecord with passing negative control (I-OP-1), KPI review, DECISION_REGISTER entry. The router never self-modifies its table at runtime.

## 5. Redundant operation detection

- Router emits `redundant_candidate` flag when an identical (task_class, normalized args) DecisionTrace exists within TTL; execution layer may then serve from cache (CACHE_SPECIFICATION.md). Detection only — dedup decision belongs to cache policy.

## 6. Negative controls (tests)

- Stale registry ⇒ rejection. Unverified preferred tool on critical class ⇒ fallback. Two candidates tie ⇒ lexical order. Denylist hit ⇒ refusal with rule refs.