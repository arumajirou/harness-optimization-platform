# PHASE 0 — Immutable Baseline Manifest (UATEP v1.1)

Status: immutable record. Generated 2027-01-01T17:04+09:00 JST. Supersedes no prior evidence; complements `evidence/PHASE0_BASELINE.md` (v1.0).

## Repository and branch

| Item | Value |
|---|---|
| Repository | https://github.com/arumajirou/harness-optimization-platform |
| Audit branch | `docs/uatep-spec-20270101` |
| Branch HEAD (local == remote, FF-safe) | `4b67869e5b54ce02c6d640791256798b1c0e5ba6` |
| Branch tree SHA | `3d52b81b7c1514a0810a47415ada68c451e3f158` |
| Base commit (v1.0 baseline) | `f01b4f41c4facdaea79c447ef6d27ff5cc97a9bb` |
| origin/main HEAD at audit time | `a46bac6d9d2965a5df8f32bc0430c0bdd7463ca1` |
| Divergence base..origin/main | **41 commits** (previously reported "43" — stale, corrected) |
| Isolated worktree | `/mnt/e/env/harness/worktrees/uatep-spec-20270101` (clean at audit start) |
| Canonical checkout | `/mnt/e/env/harness/harness-optimization-platform` — 111 dirty entries, preserved untouched |

## Issue / PR relationships (read-only)

- Open issues: #62 (release epic), #61 (audit v1.0 RP-01–04), #60 (P0 GPU exclusivity), #53 (async DAG), #38–#33 (benchmark epic B01–B05).
- Open PRs: #67 (reliability repair v2), #66 (quality orchestration), #65 (campaign safety slice), #59 (adaptive executor), #57 (benchmark stop/restore).
- CI: `pull_request` + `workflow_dispatch` only; no dispatch during this mission. Latest run: success on `feat/all-benchmark-integrations` (run 53103476361).
- No new Issue/PR created by this audit (duplicate-prevention rule).

## Existing tool versions (probed 2027-01-01, see audit/TOOL_INVENTORY.md)

rtk 0.42.0, trs 0.14.1, headroom 0.32.1, inspect 0.3.299, harbor 0.20.0, gitleaks 8.30.1, codex-cli 0.180.0, Hermes Agent v1.1.2+4809.gf152a40, uv 0.11.32, pytest 9.0.2 (system) / repo venv via `python -m pytest`, ruff 0.17.8, mypy 2.5.0, ast-grep 0.51.4, rg 15.1.0 (/usr/bin) with 15.2.0 shadowed under ~/.hermes/tools, fd 10.3.0, fzf 0.67.0, jq 1.8.1, yq 3.4.3, py-spy 0.4.4, glances 4.5.5, cargo 1.101.0, sccache 0.23.0, cargo-nextest 0.9.155, cargo-deny 0.22.3, cargo-audit 0.23.0, just 1.60.0, sd 1.0.0, watchexec 2.10.0, tmux present (version not reported by `--version`), procs 0.14.12, **opencode: binary ABSENT** (config dir present). PyYAML 6.0.4 available to validator.

## Package hashes

- v1.0 package: 55 SHA256-verified files (`SHA256SUMS`, 55 lines) + validator + this audit tree.
- v1.1 SHA256SUMS regenerated after all edits (Phase 12 evidence).

## Historical measurements (not re-run; labeled historical)

- Serial pytest 52.39 s; xdist 4 workers 14.15 s; 660 passed / 2 skipped; ≈3.70x speedup.
- RTK historical token savings 93.6% (token accounting ≠ wall clock).
- sccache: 1 hit / 1 miss in one Rust library experiment.