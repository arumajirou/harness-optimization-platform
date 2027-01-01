# SRS — Software Requirements Specification (UTEP v1.0)

Status: DESIGN_ONLY. Expands PRD requirement IDs into system-level detail. IDs are stable.

## 1. External interfaces

- CLI: `uatep` (see CLI_SPECIFICATION.md).
- Local API: HTTP loopback service (see API_SPECIFICATION.md) — same contracts as CLI, single writer.
- Agent hooks: pre/post execution hooks per AGENT_INTEGRATION_SPECIFICATION.md.

## 2. Functional requirements (system level)

### 2.1 Discovery & registry (UTEP-R-DIS-*)

- FR-1: Scan configured search paths + PATH; resolve each candidate executable to an absolute path.
- FR-2: Version probe: run `<tool> --version` (bounded timeout 5 s); record stdout hash; failure → `version_status=unverified`.
- FR-3: Capability probe per task class (registry spec §3 table); capability is `unverified` until a probe succeeds.
- FR-4: Collision detection: same basename resolving to different absolute paths, or shell alias/function shadowing a binary; report both, resolve deterministically (absolute path wins; alias recorded as metadata).
- FR-5: Registry is a persisted, hash-stamped document; readers must reject stale registry (source mtime/hash mismatch).

### 2.2 Command router (UTEP-R-RT-*)

- FR-6: Input: task class + constraints (deadline, resource class, workspace). Output: ordered candidate plan with selection rationale.
- FR-7: Selection order: capability-verified preferred tool → task-class fallback chain → generic fallback (`sh -c` equivalent only when explicitly allowed by policy).
- FR-8: Correctness-critical task classes (verification, secret scanning, evidence hashing) reject tools whose capability probe failed for the critical function.
- FR-9: Every routing decision emits a Decision Trace (inputs, candidates considered, scores, chosen, fallback reason).

### 2.3 Execution engine (UTEP-R-EX-*)

- FR-10: Single execution entrypoint; agents must not bypass it for governed tool classes (enforcement point defined per agent).
- FR-11: Policy evaluation before spawn: allowlist, denylist, approval gate, timeout budget, resource limits (CPU concurrency ≤8, GPU exclusivity per repository policy).
- FR-12: Process group management: spawn in new process group; deadline → killpg; zero surviving children is an acceptance criterion (pattern already proven in this repo: supervisor killpg, PR #64/#68 lineage).
- FR-13: Evidence Record per execution: command, resolved path+version, cwd, env subset (redacted), exit code, latency, output hash, raw-output path, policy verdict.
- FR-14: Retry budget per task class; retry decisions recorded; timeout never blindly re-sent (aligns repo contract A06).

### 2.4 Agent integration (UTEP-R-AG-*)

- FR-15: Integration adapters for OpenCode, Hermes, Codex using each agent's official hook/plugin/permission mechanism; mechanisms that could not be verified against official docs are marked `unverified` (e.g., opencode binary is absent in the baseline environment — Phase 0 evidence).
- FR-16: Controls labeled `mandatory` (enforced by engine/hook) or `advisory` (prompt/doc guidance). Compliance metrics count mandatory only.

### 2.5 Optimization (UTEP-R-OP-*)

- FR-17: Dedup: identical (command, env-hash, cwd-hash) within TTL → cached result replay with `cache_hit=true` evidence; cache key binds tool version hash.
- FR-18: DAG scheduler: validates acyclicity, topological order, bounded workers, single-writer for mutating tasks.
- FR-19: Compression adapters (RTK/TRS classes) wrap output for token economy but always retain raw output when the task class is verification-critical; errors are never compressed away (exit code + stderr preserved structurally).

### 2.6 Security & quality (UTEP-R-SEC-*, UTEP-R-Q-*)

- FR-20: Security gates (THREAT_MODEL.md controls) fail closed; gate failure stops the execution path and is recorded.
- FR-21: Benchmark harness: ≥3 repetitions, median+variance, fixed source SHA, negative controls; token savings reported separately from wall-clock.
- FR-22: All artifacts (requirements, tasks, KPIs, evidence) carry stable IDs; RTM/acceptance matrices machine-readable and validated.

## 3. Data requirements

- Persisted stores: registry document, execution log (append-only), cache index, evidence store, KPI register. Local SQLite + files follows existing repo convention (`src/optimizer_platform` persistence patterns); no new database server.

## 4. Design constraints

- Python 3.14 / uv / ruff / mypy / pytest toolchain (repo standard).
- Domain logic independent of SDKs and persistence (repo AGENTS.md).
- Never weaken existing evaluators, quality floors, or operator policies.