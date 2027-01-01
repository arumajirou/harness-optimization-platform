# EXECUTION_ENGINE_SPECIFICATION (UTEP v1.0)

Requirement anchors: UTEP-R-EX-01/02/03/04. State machine: C4_ARCHITECTURE.md L3.

## 1. Single entrypoint

All governed executions spawn through the supervisor. Bypass attempts for governed classes are detectable (evidence coverage gap ⇒ KPI-02 failure, investigated as incident).

## 2. Process management

- Spawn in a new process group (`setsid`/`start_new_session`); track PGID.
- Deadline: on timeout ⇒ `killpg(PGID, SIGTERM)` → grace → `SIGKILL` → verify zero surviving children (process-group probe) before terminal state (I-EX-2).
- Pattern proven in this repo: supervisor process-group kill shipped in f01b4f4 with zero-surviving-children tests — UTEP reuses the pattern, not the code, until implementation.

## 3. Resource controls

- CPU concurrency ≤ 8; GPU concurrency ≤ 1 (repository policy, NFR-11); repo writers ≤ 1 (single-writer).
- Memory/disk caps per task class in policy document; exceeded ⇒ kill + evidence(resource_limit).

## 4. Structured evidence per execution (UTEP-R-EX-02)

Fields: command, resolved tool path+version, cwd, redacted env subset, exit code, latency_ms, stdout/stderr/output hashes, raw_output_path, policy verdict, retry index, cache_hit.

## 5. Retries (UTEP-R-EX-04)

- Budget per task class (policy doc); each retry appends a Decision Record with reason.
- Timeout ⇒ no blind resend: retry only after timeout evidence + (for critical classes) human/verifier decision.
- Unbounded retries = 0 (KPI-08) enforced by budget counter in session aggregate.

## 6. Sessions & cancellation

- Persistent session records allow post-hoc audit; `/cancel` performs the same killpg path as timeout.

## 7. Logging

- JSONL structured events with correlation id (NFR-09); log compression is an operator-level concern, never applied to evidence files.