# Local extended Harness executors implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Execute the six locally implementable H surfaces through an allowlisted local runner, while keeping paid live calls/model downloads as an explicitly partial, unexecuted A15 contract.

**Architecture:** `LocalHarnessExecutor` subclasses the existing `LocalSandboxRunner` and delegates every subprocess to the existing allowlist, timeout, redaction, diff, and fresh-workspace implementation. It adds orchestration around those calls; domain memory logic remains SDK- and persistence-independent. The runtime composes the subclass without changing the existing `LocalSandboxRunner` rejection contract.

**Tech Stack:** Python 3.12 standard library, pytest, existing `ExecutionRequest`/`ExecutionResult` contracts.

**Spec:** `docs/architecture/HARNESS_OPTIMIZATION.md`, `docs/integrations/REMAINING_STATUS.md`, and the user-approved 案A scope.

## Global Constraints

- No real API call, credential use, GPU, Docker, model download, or existing-process stop/restart.
- CPU concurrency is capped at 8; every subprocess remains allowlisted and `shell=False`.
- Test split and secret material never enter memory or optimizer context.
- Unknown costs remain unknown; explicit role costs use the existing cost categories.
- Slice 3 evaluator, hidden-test, quality-floor, and operator-policy optimization is excluded.
- TDD: each slice has a observed Red run before its minimal implementation and a Green run afterward.

## Review Focus

- Nested role/step/skill commands must pass the same operator allowlist before any workspace is created.
- Parallel and agent calls must use distinct workspaces and must not share a SQLite DB or output file.
- A timeout must not trigger an automatic replan/retry; uncertain cost must remain unknown.
- Memory keys/values containing secrets, and test-split entries, must be rejected rather than redacted into apparently safe entries.
- Skill versions must be fixed; `latest`, `main`, and `master` are not accepted.
- A15 validation must not open a socket or download a model, even when opt-in fields are present.

## Task 1: Extended local executor foundation and H02

**Files:**
- Create: `src/optimizer_platform/integrations/sandboxes/local_harness.py`
- Modify: `src/optimizer_platform/integrations/sandboxes/local.py`
- Modify: `src/optimizer_platform/contracts/harness.py`
- Test: `tests/unit/integrations/test_local_extended_harness.py`

**Interfaces:** `LocalHarnessExecutor.run(ExecutionRequest) -> ExecutionResult`; nested calls use `LocalSandboxRunner.run` and explicit `role`, `cost_category`, and optional `cost_micro_usd` metadata.

- [x] Write a failing H02 test with supervisor/worker argv commands and explicit role costs; assert delegation order, distinct workspaces, and aggregated cost.
- [x] Run that test and confirm Red because the extended executor/validation is absent.
- [x] Add the subclass hook and minimal supervisor/worker orchestration; preserve basic `LocalSandboxRunner` behavior.
- [x] Run the focused test and existing local-runner tests; confirm Green.

## Task 2: H03 planning and replan evidence

**Files:** Modify `local_harness.py`, `contracts/harness.py`, and the extended test file.

- [x] Write failing tests for planner invocation and failure-triggered replan invocation/call counts; include a timeout case proving no automatic replan.
- [x] Confirm Red, then implement planner/replan commands with explicit cost categories and no timeout retry.
- [x] Run focused and related tests; confirm Green.

## Task 3: H09 memory domain and executor

**Files:**
- Create: `src/optimizer_platform/modules/execution/memory.py`
- Modify: `local_harness.py`, `contracts/harness.py`, and the extended test file.

**Interfaces:** `LocalMemory.save/search/forget` operate on validated non-secret entries; the runner exposes memory operation results in `ExecutionResult.output`.

- [x] Write failing save/search/forget tests plus test-split and secret rejection tests.
- [x] Confirm Red, then implement the standard-library memory store and runner integration.
- [x] Run focused and related tests; confirm Green.

## Task 4: H10 multi-agent execution and cost/conflict evidence

**Files:** Modify `local_harness.py`, `contracts/harness.py`, and the extended test file.

- [x] Write failing tests for role commands, per-role costs, bounded concurrency, distinct workspaces, and conflict count.
- [x] Confirm Red, then implement at most 8 worker threads and deterministic result ordering.
- [x] Run focused and related tests; confirm Green.

## Task 5: H11 sequential/parallel/DAG/event-driven steps

**Files:** Modify `local_harness.py` and the extended test file; modify runtime task validation if steps require it.

- [x] Write failing tests for dependency order, parallel isolation, DAG ordering, event triggering, and cycle/unknown-dependency rejection.
- [x] Confirm Red, then implement validated step scheduling with fresh workspaces and aggregated results.
- [x] Run focused and related tests; confirm Green.

## Task 6: H14 fixed-version skills

**Files:** Modify `local_harness.py`, `contracts/harness.py`, and the extended test file.

- [x] Write failing tests for matching/nonmatching triggers, fixed-version enforcement, execution records, and false-trigger records.
- [x] Confirm Red, then implement trigger evaluation and allowlisted skill calls.
- [x] Run focused and related tests; confirm Green.

## Task 7: A15 opt-in contract only

**Files:**
- Create: `src/optimizer_platform/integrations/models/live_call_policy.py`
- Test: `tests/unit/integrations/test_live_call_policy.py`

**Interfaces:** `LiveCallPolicy.from_mapping(...).validate()` returns a serializable plan and never performs I/O.

- [x] Write failing tests for required opt-in approval, budget/data/credential boundaries, fixed model references, and prohibition of network/model-download execution.
- [x] Confirm Red, then implement validation only. Keep the existing runtime external-call rejection unchanged.
- [x] Run focused tests; confirm Green. A15 remains `partial`, not `complete`, until separately approved live evidence exists.

## Task 8: Runtime composition and final verification

**Files:** Modify `bootstrap/runtime.py`, runtime tests, `docs/integrations/REMAINING_STATUS.md`, and run logs.

- [x] Add a failing runtime composition test for an extended local candidate and nested allowlist rejection.
- [x] Confirm Red, then compose `LocalHarnessExecutor` while retaining `isinstance(..., LocalSandboxRunner)` compatibility.
- [x] Run focused tests, standard full suite, Optuna/Opik full suite, fake E2E, fake-demo, executable E2E, compileall, and diff checks.
- [x] Update the 41-item matrix honestly: six H items complete; A15 partial with weight exactly `0.5`; no unstarted B item within the approved local scope.
