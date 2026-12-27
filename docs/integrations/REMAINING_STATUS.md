# Remaining implementation status (2026-12-27)

## Conclusion

- Branch: `impl/remaining-20261227` (base `main` / `b91f1c9`).
- A: 11 local partial items completed at the fake/contract level.
- B: 20 items remain approval-pending for real connections. Their fake contracts are verified; real SDK/API/Docker/model operations are `NOT_RUN`.
- Slice 3 evaluator changes are excluded. No evaluator, hidden-test, quality-floor, or operator-policy optimization was performed.
- The original 31-item judgment was not present in the repository or session files. The inventory below is a documented reconstruction from `docs/`, `catalog/`, code, and tests; it is not a claim to reproduce the missing original list verbatim.

## A — 11 completed local items

| ID | Completion evidence |
|---|---|
| R02 | `contracts/harness.py`, editable H surfaces, protected policy rejection, stable complete-config hash and export/import round-trip |
| R10 | `EvidenceManifest` and `PromotionEvidence` identity/validation contracts; existing local artifact/provenance tests remain green |
| H01 | `modules/tasks/domain.py::select_tasks_for_config` limits and orders tasks; invalid permutations are rejected |
| H04 | `LocalSandboxRunner` enforces command/tool allowlists before workspace creation |
| H08 | `context_policy.max_chars` truncation is applied and reported |
| H12 | Only the verified `local` workspace profile is enabled; Docker/other profiles are rejected before execution |
| H13 | `diff_policy.allowed_paths` violations fail the result; automatic correction/revert is explicitly unsupported |
| H15 | Output redaction, applied-surface metadata, and evidence references are covered by local contract tests |
| H16 | Command allowlist, fresh workspace isolation, and safe security-control validation are covered |
| A07 | Existing reservation/trial/execution/evaluation/promotion recovery tests pass (`39 passed` related recovery/process tests) |
| A14 | Existing owned-process startup, timeout cleanup, and pre-existing-server lifecycle tests pass |

## B — 20 approval-pending items

### Frame-only adapters (10)

`strands_evals`, `agentopt`, `auto_harness`, `airbnb_aho`, `harness2`, `gepa`, `dspy_gepa`, `cisco_fapo`, `opik`, `agent_lightning`.

The injected fake contracts pass. Real SDK/CLI/API mapping and connection require individual approval; catalog `real_connection` remains `NOT_RUN`.

### Unstarted external items (10)

- `rtk`, `headroom`, `context-mode`, `claude-mem`, `billion-context`, `tare`, `context-compress`, `lclm`
- real Docker isolation
- authorized external API smoke

The fake compression audit passes, but no third-party candidate was executed. Catalog mode returned the expected exit code 1 with every candidate `run_count=0`; Docker and external API were not called.

## Verification

- Full suite: `PYTHONPATH=src python3 -m pytest tests -o addopts='' -q` → **309 passed**.
- Recovery/process tests: **39 passed**.
- Fake/contract integration tests: **48 passed**.
- `python3 -m compileall -q src tests` and `git diff --check` → exit 0.
- `PYTHONPATH=src python3 examples/fake_experiment/run.py` → `fake E2E example: PASS` (promotion, restart, rejection, hold, rollback).
- `PYTHONPATH=src python3 -m optimizer_platform.interfaces.cli.main --db <temporary> fake-demo` → exit 0; same PASS/FAIL/INCONCLUSIVE/restart/rollback scenarios.
- `PYTHONPATH=src python3 -m optimizer_platform.interfaces.cli.context_compression_audit --run-id remaining-fake --output <temporary>/report.json --mode fake` → exit 0; `summary.PASS=1`, `performance_claim=false`.
- Catalog mode without `--execute` → expected exit 1; all listed candidates have `run_count=0`.

## Approval required

1. Authorize an isolated environment to verify the arguments, output, and runtime behavior of the pinned AutoHarness CLI (`kayba-ai/autoharness`); real connection remains `NOT_RUN`.
2. Authorize each real SDK/CLI installation and fixed-version mapping for the 10 frame-only adapters.
3. Authorize real Opik/Agent Lightning endpoints, credentials, datasets, budgets, and execution environment; Agent Lightning also requires GPU/training approval.
4. Authorize real Docker isolation and an external API smoke with explicit budget/data/credential boundaries.
5. Provide authorized offline dependencies, model checkpoints, and licensing review for the eight unstarted compression candidates.

No push, merge, main change, external API call, credential use, GPU job, Docker execution, model download, or existing-process stop/restart was performed.
