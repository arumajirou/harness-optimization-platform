# Phase 0 — Baseline Evidence (2027-01-01, JST)

Status: VERIFIED (inspection only; no source changes in canonical checkout).

## Repository state

- Repo: `arumajirou/harness-optimization-platform` (origin: git@github.com).
- Canonical checkout: `/mnt/e/env/harness/harness-optimization-platform`, branch `feat/quality-gate-hardening-20270101`, HEAD `f01b4f41c4facdaea79c447ef6d27ff5cc97a9bb`, 111 dirty entries preserved untouched.
- Local branch is 43 commits behind `origin/feat/quality-gate-hardening-20270101` (`e5229b8d`); remote `main` at `a46bac6d`.
- This spec work uses an isolated worktree: `/mnt/e/env/harness/worktrees/uatep-spec-20270101`, branch `docs/uatep-spec-20270101` (base `f01b4f4`). No main modification, no merge, no force-push, no dispatch.

## GitHub state (gh CLI, 2027-01-01)

- Open Issues: #62, #61, #60, #53, #38, #37, #36, #35, #34, #33.
- Open PRs (exact HEADs): #67 `e0c7f9f`, #66 `e5229b8`, #65 `35f3a04`, #59 `21ff070`, #57 `83daafa`.
- Recently merged: #68 `c80d96b`, #64 `8bcfd1a`, #63 `9b43727`, #58, #56, #55, #54, #52, #51, #50, #49, #48, #47, #46, #45.
- Latest CI run: 53103476361, workflow `CI`, SHA `83daafa`, conclusion `success`.
- Prior closed feature Issues F01–F17 (#14–#30) and Epic #13 are closed; #33 benchmark epic remains open.

## Installed tool verification (command -v / --version)

| Tool | Version | Present |
|---|---|---|
| ripgrep (rg) | 15.1.0 | yes |
| fd (fdfind) | 10.3.0 | yes |
| fzf | 0.67.0 | yes |
| ast-grep | 0.51.4 | yes |
| just | 1.60.0 | yes |
| sd | 1.0.0 | yes |
| watchexec | 2.10.0 | yes |
| tmux | (present) | yes |
| RTK | 0.42.0 | yes |
| TRS | 0.14.1 | yes |
| uv | 0.11.32 | yes |
| python3 | 3.14.9 | yes |
| ruff | 0.17.8 | yes |
| mypy | 2.5.0 | yes |
| pytest | 9.0.2 | yes |
| cargo / rustc | 1.101.0 | yes |
| sccache | 0.23.0 | yes |
| cargo-nextest / cargo-deny / cargo-audit | present | yes |
| jq / yq / procs | present | yes |
| codex, hermes | present (~/.local/bin) | yes |
| opencode | not found on PATH | **no — gap** |

Note: "installed" ≠ "operationally integrated". No alias/collision audit has been run yet (task T-03).

## Historical measurements (NOT reproduced here; treat as historical)

- Serial pytest 52.39 s; xdist 4 workers 14.15 s; 660 passed / 2 skipped; speedup ≈ 3.70x.
- RTK historical token savings 93.6% (token accounting, not wall-clock).
- sccache: 1 hit / 1 miss in one Rust library experiment.

## Existing documentation assets (reused, not duplicated)

- `docs/requirements/REQUIREMENTS.md` (R01–R10), `docs/requirements/DECISIONS.md`
- `docs/architecture/DDD.md`, `MDD.md`, `DIRECTORY_STRUCTURE.md`, `INTEGRATED_PLATFORM.md`, `HARNESS_OPTIMIZATION.md`
- `docs/implementation/TDD.md` (A01–A15), `EXECUTION_POLICY.md`, `FULL_COMPLETION_ROADMAP.md`, `FINAL_ACCEPTANCE.md`, `COMPLETION_MATRIX.md`
- `docs/operations/SHELL_PERFORMANCE.md`, `GITHUB_IMPLEMENTATION_GUIDE.md`, `APPROVAL_GATES.md`
- `catalog/acceptance_ledger.yaml` is the single source of current acceptance state.

## Unresolved at baseline

- opencode executable not found; agent integration for OpenCode must specify install/verification prerequisite.
- Local branch is behind remote; spec base SHA pinned to `f01b4f4` and recorded here.