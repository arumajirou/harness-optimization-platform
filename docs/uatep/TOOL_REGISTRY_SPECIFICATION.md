# TOOL_REGISTRY_SPECIFICATION (UTEP v1.0)

Requirement anchors: UTEP-R-DIS-01/02/03, UTEP-R-RT-03.

## 1. Discovery

- Search roots: `PATH` directories + configured extra roots (e.g., `~/.local/bin`, cargo bin).
- Each candidate: resolve to absolute path; reject symlinks-to-missing; record basename collisions.
- Alias detection: shell function/alias shadowing (bash `type -a` probe) recorded as metadata; absolute binary path always wins for execution.

## 2. Verification (execution-verified, never assumed)

- Version probe: `<abs_path> --version`, 5 s timeout; success ⇒ version recorded; failure ⇒ `version_status=unverified`.
- Capability probe per task class below; probe = a minimal real invocation whose success criteria are defined per class (e.g., text_search: `rg --version` + a match against a fixture; python_test: `pytest --version` + collect-only on a temp fixture).
- "Installed means operationally integrated" is explicitly false; unprobed tools are listed but never preferred.

## 3. Capability categories (preferred tools — baseline environment, Phase 0 evidence)

| Task class | Preferred | Fallback chain | Verified present |
|---|---|---|---|
| text_search | rg | grep -Rn | yes (15.1.0) |
| file_discovery | fd | find | yes (10.3.0) |
| structural_code_search | ast-grep | grep + manual | yes (0.51.4) |
| json_processing | jq | python3 -c | yes |
| yaml_processing | yq | python3 + pyyaml | yes |
| output_compression | rtk / trs | none (advisory only) | yes (0.42.0 / 0.14.1) |
| python_test | pytest (-n when xdist installed) | python -m pytest | yes (9.0.2) |
| rust_test | cargo nextest | cargo test | yes |
| file_watching | watchexec | polling loop | yes (2.10.0) |
| task_automation | just | make / shell | yes (1.60.0) |
| python_env | uv | python3 -m venv | yes (0.11.32) |
| rust_compile_cache | sccache | none | yes (0.23.0) |
| process_inspection | procs | ps | yes |
| interactive_selection | fzf | none (human-only class) | yes (0.67.0) |

## 4. Rules

1. Correctness-critical classes (verification, secret scanning, evidence hashing) reject unverified preferred tools (UTEP-R-RT-03).
2. Registry refresh invalidates in-flight routing snapshots (hash mismatch ⇒ routing error, exit 6).
3. Collision report is part of every `registry report`; unresolved collisions demote the ambiguous name from preference.
4. No tool is added to preference without a passing probe; probe evidence is stored (probe_evidence_ref).

## 5. Known gaps

- opencode absent from baseline PATH (Phase 0 evidence) — agent integration, not registry, concern; tracked in RISK_REGISTER.