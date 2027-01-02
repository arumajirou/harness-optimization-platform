# Benchmark integrations

Scope: Terminal-Bench, EvalPlus HumanEval+/MBPP+, SWE-bench Pro/Verified/Lite,
BFCL, LongBench v2, LongMemEval, LiveCodeBench, lm-eval, and the existing
harness surface checks. The implementation uses a dedicated worktree based on
`887e9fe`; existing worktrees and services are preserved.

Acceptance slices:

1. Typed benchmark catalog, explicit version/task selection, bounded run plans,
   and normalized per-task evidence. Missing/error results never become passes.
2. Native runner integrations using upstream task and scoring formats. Local
   model generation uses the existing OpenAI-compatible endpoint. Generated code
   evaluation runs in an isolated evaluator, not in the controller process.
3. CLI list/doctor/prepare/plan/run/import-results/status and durable evidence.
   Independent suite results retain their own metrics and are not averaged into
   a misleading cross-benchmark score.
4. Isolated dependency/source preparation with pinned revisions and manifests;
   reuse installed Harbor, EvalPlus images and lm-eval where possible.
5. Contract tests with upstream-shaped artifacts, bounded subprocess/HTTP E2E,
   real installed-tool checks, focused lint/typecheck, and project regression.

All suite implementations are required. Dependency availability, native-tool
verification, dataset availability and live model evaluation are recorded
separately. A fixture test does not establish a live benchmark score.

The 10-hour optimization campaign is a subsequent run, not part of dependency
installation. Public task suites use explicit selected general development
tasks. Dataset answers and verifier assets remain outside candidate prompts.
