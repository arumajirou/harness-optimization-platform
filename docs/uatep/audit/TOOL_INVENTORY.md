# TOOL_INVENTORY — probed toolchain states (Phase 4)

Probed 2027-01-01T17:03+09:00 JST on the audit host. State vocabulary (not interchangeable): **INSTALLED** (binary on PATH + version reported) / **AVAILABLE** (path resolvable, version not confirmed) / **INTEGRATED** (wired into an agent workflow with config evidence) / **ENFORCED** (bypass blocked by policy mechanism) / **VERIFIED** (independent test evidence). Only INSTALLED/AVAILABLE were probed here; INTEGRATED+ requires config/test evidence and is labeled conservatively.

| Tool | Path | Version | State | Notes |
|---|---|---|---|---|
| ripgrep (rg) | /usr/bin/rg | 15.1.0 | INSTALLED | shadowed copy 15.2.0 under ~/.hermes/tools (PATH order wins: /usr/bin) — collision documented for router |
| fd | ~/.local/bin/fd | 10.3.0 (fdfind) | INSTALLED | |
| fzf | /usr/bin/fzf | 0.67.0 | INSTALLED | |
| ast-grep | ~/.local/bin/ast-grep | 0.51.4 | INSTALLED | `sg` on PATH is util-linux newgrp (2.41.3), NOT ast-grep — alias collision; router must resolve `ast-grep` by absolute path |
| uv | ~/.local/bin/uv | 0.11.32 | INSTALLED | repo venv: `.venv/bin/python -m pytest` (bare `.venv/bin/pytest` silently collects 0) |
| pytest | /usr/bin/pytest | 9.0.2 | INSTALLED | repo canonical: venv python -m pytest; pytest-xdist/pytest-benchmark in venv (xdist import ok) |
| ruff / mypy | ~/.local/bin | 0.17.8 / 2.5.0 | INSTALLED | not in .venv; use `uv run --extra dev` |
| py-spy / glances | ~/.local/bin | 0.4.4 / 4.5.5 | INSTALLED | profiling/monitoring only; no GPU workload run |
| cargo/sccache/nextest/deny/audit | ~/.cargo/bin | 1.101.0 / 0.23.0 / 0.9.155 / 0.22.3 / 0.23.0 | INSTALLED | Rust supply-chain + test tooling available |
| RTK | ~/.local/bin/rtk | 0.42.0 | INSTALLED | output compression; historical 93.6% token savings only |
| TRS | ~/.cargo/bin/trs | 0.14.1 | INSTALLED | |
| headroom | ~/.local/bin/headroom | 0.32.1 | INSTALLED | proxy/compression/cache/telemetry layer |
| inspect / harbor | ~/.local/bin | 0.3.299 / 0.20.0 | INSTALLED | evaluation tooling; not run (no GPU) |
| just / sd / watchexec / tmux / jq / yq / procs | various | 1.60.0 / 1.0.0 / 2.10.0 / present / 1.8.1 / 3.4.3 / 0.14.12 | INSTALLED | tmux `--version` produced no output → version AVAILABLE-not-confirmed |
| gitleaks | ~/.local/bin/gitleaks | 8.30.1 | INSTALLED | used for Phase 12 secret scan of docs/uatep |
| codex | ~/.local/bin/codex | codex-cli 0.180.0 | INSTALLED | agent integration target |
| Hermes | ~/.local/bin/hermes | v1.1.2+4809.gf152a40 | INSTALLED | agent integration target |
| opencode | **ABSENT** | — | NOT_INSTALLED | `~/.config/opencode/` (plugins/, opencode.json 88.4K, AGENTS.md) exists → config-level INTEGRATED evidence exists for plugins, but binary absent on this host → enforcement UNVERIFIED (RISK-01, ADR-05) |
| Serena | ABSENT | — | NOT_INSTALLED | listed in mission §6; not found on host — recorded as gap, not assumed |

Invocation/contract notes: all version probes used bounded 6 s timeout; failures recorded as unverified rather than guessed. Mandatory-vs-optional per TOOL_REGISTRY_SPECIFICATION.md §fallback table; no tool is mandatory for this documentation mission except validator (stdlib) + git + sha256sum + gitleaks (Phase 12).