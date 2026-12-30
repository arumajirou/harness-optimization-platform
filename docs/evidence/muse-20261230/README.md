# Muse optimization evidence

Date: 2026-12-30
Status: PARTIALLY_VERIFIED

## Recorded observations

- Adapter combination benchmark: 3,520 trials.
- Baseline: 93.627 seconds.
- Thinkingless 4.0: 44.617 seconds.
- Thinkingless 4.0: 6,658 generated tokens.
- Baseline: 18,319 generated tokens.
- Caveman 0.5 + Thinkingless 2.0:
  3/3 short graded tasks passed.
- Automatic tool calling: 0/8 passed.
- Forced tool calling recovery: 6/6 passed.
- Extended forced-control validation: 16/16 passed.
- Holdout benchmark interrupted at 536/2,880 trials.

The observations above originate from prior local
experiment reports. Protocols differ across experiments.

## Limitations

- Dynamic tool-choice controller is not implemented.
- Automatic tool necessity detection is not verified.
- Actual OpenCode agent execution is not verified.
- Actual 512K input is not verified for this adapter.
- Holdout validation remains incomplete.
- Production adoption is not authorized.
- Two original audit scanner findings remain unresolved.

## Publication scope

Only selected numerical and Boolean evidence is included.

No model weights, adapter weights, runtime source,
live configuration, raw API responses or original
scanner findings are included.

This publication does not certify the original
repositories or original audit files as secret-free.

See MANIFEST.json for evidence coverage and exclusions.

No benchmark was repeated for this publication.
