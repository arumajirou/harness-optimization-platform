# OUTPUT_COMPRESSION_SPECIFICATION (UTEP v1.0)

Requirement anchors: UTEP-R-OP-03. Tools evaluated separately: RTK 0.42.0, TRS 0.14.1 (Phase 0 evidence: both present).

## 1. Principles

1. Compression is a token-economy layer over output, never over semantics: exit code, error status, and failure detail are structurally preserved in evidence and in the post-hook summary.
2. Raw output is always retained on disk (raw_output_path) for any class that may need machine verification; verification-critical classes disable compression entirely (policy `compress: false`).
3. Compressed output must not hide errors: if stderr is non-empty or exit != 0, the summary must include the error digest (first N lines / hash reference) regardless of compression.

## 2. RTK vs TRS evaluation plan (separate, per mission §6)

| Aspect | RTK | TRS |
|---|---|---|
| Role candidate | output compression wrapper | output compression wrapper |
| Historical claim | 93.6% token savings (historical, token accounting ≠ wall-clock) | not measured in baseline evidence |
| Evaluation | independent benchmark: same workload, reps ≥3, median+variance; wall-clock AND token metrics reported separately; negative control: error-hiding test (failing command must still surface failure) | same |
| Decision rule | adopt per task class only if negative control passes and savings reproduced | same |

No adoption decision is made in this documentation mission (DESIGN_ONLY).

## 3. Interface

- Compression adapter sits behind an output-adapter port (anti-corruption); engine writes raw first, adapter summarizes after.
- Summary format contract: `{exit_code, error_digest?, token_estimate, raw_output_path, truncated: bool}`.

## 4. Negative controls (required tests)

- Failing command + compression ⇒ summary contains error digest; evidence exit code equals real exit code.
- Truncation ⇒ `truncated: true` set; raw path resolvable.