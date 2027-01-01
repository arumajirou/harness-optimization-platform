# PRODUCT_VISION — Universal Agent Tool Enforcement Platform (UTEP)

Status: DESIGN_ONLY (specification mission; no implementation authorized).

## Vision

AI coding agents (OpenCode, Hermes, Codex, compatible) currently invoke shell tools by prompt-level
convention. Prompts are advisory: they cannot prove which tool ran, whether the right tool was chosen,
whether output was truncated in a way that hides failures, or whether a policy was enforced.

UTEP makes tool usage **discoverable, selectable, enforceable, and evidenced**:

1. **Discover** — an authoritative registry of installed executables, versions, capabilities, and
   conflicts, verified by execution (not by name).
2. **Select** — a deterministic, auditable command router that maps a task class to the best
   installed tool, with explicit fallbacks and never sacrificing correctness for speed.
3. **Execute** — a policy-gated execution engine: allowlists/denylists, timeouts, resource limits,
   process-group management, structured evidence capture.
4. **Verify** — exit codes, latency, and result records bound to content hashes; false success is
   a security-gate failure, not a metric.

## Why enforcement, not advice

A prompt alone does not guarantee tool usage. UTEP therefore prefers **enforceable mechanisms with
observable evidence**: hooks at agent boundaries, a single execution entrypoint, and append-only
evidence records. Advisory recommendations are labeled as such and never counted as compliance.

## Target users

- Agent operators running local LLM + proxy + agent UI stacks who need reproducible, auditable tool use.
- Platform maintainers who need KPI evidence (token/wall-clock savings, dedup rate, verification integrity).
- Security reviewers who need a threat model and gate definitions, not folklore.

## Success looks like (targets, not results — see KPI_SPECIFICATION.md)

Correct tool selection ≥95%, evidence coverage 100%, duplicate command reduction ≥80%,
zero false-successful verification, zero unbounded retries, zero unapproved privileged execution.

## Non-goals

- Not a model trainer, not a GPU scheduler product (GPU exclusive locking is a policy gate only).
- Not a replacement for the optimizer platform's harness optimization (H01–H16); UTEP is the
  execution/enforcement substrate those campaigns may consume.
- No production implementation in this mission.