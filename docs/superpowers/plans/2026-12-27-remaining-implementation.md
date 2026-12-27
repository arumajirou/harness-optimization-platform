# Remaining implementation inventory Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Complete the locally verifiable part of the 31-item remaining-implementation inventory without enabling any real external connection.

**Architecture:** Keep the existing Control Plane and ports. Add harness-surface contracts and an allowlisted local harness runner beside the existing sandbox, then verify the existing recovery and fake-adapter contracts. Real SDK/API/Docker/model operations remain disabled and are reported as approval-pending.

**Tech Stack:** Python 3.12+, standard library, pytest, SQLite, local subprocesses.

**Spec:** `docs/superpowers/specs/2026-12-27-remaining-implementation-design.md` and `docs/superpowers/specs/2026-12-27-oss-adapter-integration-design.md`.

## Global Constraints

- Branch: `impl/remaining-20261227`; base: `main` at `b91f1c9`.
- Do not delete or overwrite existing uncommitted user files.
- CPU only, at most 8 cores; no GPU, external API, paid operation, credential display/storage/logging, process stop/restart, or model switch.
- Slice 3 evaluator changes are excluded: do not optimize evaluators, hidden tests, quality floors, or operator policies.
- TDD: write and observe a failing test before each production behavior change.
- Run `PYTHONPATH=src python3 -m pytest tests -o addopts='' -q` after each vertical slice.
- Commit only on `impl/remaining-20261227`; no push, merge, main change, or branch switch without approval.

## Inventory reconstruction

The original 31-item judgment was not present in the repository, session files, or other refs. This inventory is therefore a documented reconstruction from the current requirements, catalog, and code, not a claim to reproduce the missing original list verbatim.

### A: 11 partial items (local fake/contract completion)

| ID | Item | Local completion |
|---|---|---|
| R02 | Complete harness candidate/version contract | Harness config DTO, validation, stable complete-config hash |
| R10 | Evidence/provenance envelope | Evidence and promotion manifests with required identity fields |
| H01 | Task decomposition | Validate decomposition and provide deterministic task selection/order in the Task Catalog |
| H04 | Tool policy | Enforce allowlist and explicit tool selection |
| H08 | Context policy | Bound input context and report truncation |
| H12 | Workspace profile | Support local profile; reject unverified profiles before workspace creation |
| H13 | Diff policy | Enforce allowed paths and report violations |
| H15 | Audit policy | Redact output and record applied surfaces/evidence references |
| H16 | Security controls | Enforce command allowlist, workspace isolation, and safe controls |
| A07 | Crash recovery | Verify reservation, trial, execution, evaluation, and promotion boundaries |
| A14 | Process lifecycle | Verify owned-process cancellation without stopping pre-existing processes |

H05 (retry), H06 (verification order), and H07 (stop policy) are existing behavior to preserve as regression coverage, not additional inventory items.

### B: 10 frame-only adapters

`strands_evals`, `agentopt`, `auto_harness`, `airbnb_aho`, `harness2`, `gepa`, `dspy_gepa`, `cisco_fapo`, `opik`, and `agent_lightning`. Their injected fake contracts exist; real SDK/CLI/API mapping and connection remain approval-pending.

### B: 10 unstarted external items

Eight context-compression candidates (`rtk`, `headroom`, `context-mode`, `claude-mem`, `billion-context`, `tare`, `context-compress`, `lclm`), plus real Docker isolation and an authorized external API smoke. Optuna is not counted again because its injected fake study contract is already present.

## Review Focus

- Unsafe policy weakening must be rejected before workspace creation or subprocess launch.
- Timeout and uncertain billing must never be retried or treated as zero cost.
- Command allowlist and diff scope must be enforced before and after execution.
- Output redaction must not expose credential assignments.
- Unsupported executor surfaces must fail explicitly rather than being silently ignored.
- Existing fake adapters must remain distinguishable from real integrations.

## Tasks

### Task 1: Harness contracts and candidate boundaries

**Files:**
- Create: `src/optimizer_platform/contracts/harness.py`
- Modify: `src/optimizer_platform/contracts/candidate.py`
- Test: `tests/unit/modules/test_harness_contracts.py`

1. Write tests for stable hashes, editable H surfaces, protected fields, unsafe memory/audit/security settings, descriptors, evidence manifests, and promotion evidence.
2. Run the focused test and confirm Red for missing behavior.
3. Implement the contracts and extend `ALLOWED_SEARCH_FIELDS` with the editable H surface fields, while keeping mandatory policy protected.
4. Run focused and full tests; record Red/Green and the suite result.

### Task 2: Allowlisted local harness execution

**Files:**
- Modify: `src/optimizer_platform/contracts/execution.py`
- Modify: `src/optimizer_platform/integrations/sandboxes/local.py`
- Test: `tests/unit/integrations/test_local_harness_runner.py`

1. Write tests for local execution, command/tool allowlists, retry vs timeout, context truncation, diff scope, redaction, cost coverage, and unsupported surfaces.
2. Run the focused tests and confirm Red for missing `LocalSandboxRunner` and request fields.
3. Implement the optional request/result metadata and the local runner without changing `LocalSandbox` behavior.
4. Run focused and full tests; record Red/Green and the suite result.

### Task 3: Recovery and process-lifecycle verification

**Files:**
- Test: `tests/integration/test_remaining_recovery.py`
- Modify only if a reproduced defect requires a focused fix.

1. Add boundary fault-injection tests for reservation, trial, execution, evaluation, and promotion recovery.
2. Add an owned-process cancellation/lifecycle test proving that pre-existing processes are not stopped.
3. Run the tests. If they pass, record that the behavior already exists and no production change is needed; if they fail, fix the root cause with a Red/Green cycle.
4. Run the full suite.

### Task 4: Fake adapter and CLI verification

**Files:**
- Modify: `var/runs/remaining-implementation-20261227/RUN_LOG.md`
- Create: `docs/integrations/REMAINING_STATUS.md`
- Test: existing contract and E2E tests; no production adapter changes unless a reproduced defect requires them.

1. Run all fake optimizer, telemetry, training, sandbox, and model-backend contract tests.
2. Run the fake experiment example and both fake CLI examples.
3. Record the 20 B items as approval-pending, with real connection `NOT_RUN` and the required approval.
4. Run the full suite, inspect the final diff, and commit only on `impl/remaining-20261227`.
