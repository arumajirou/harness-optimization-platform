# CLI_SPECIFICATION (UTEP v1.0)

Status: DESIGN_ONLY. Entry point (future): `uatep` console script via pyproject; mirrors repo CLI convention (`python -m optimizer_platform.interfaces.cli.main` pattern).

## Commands

| Command | Purpose | Requirement |
|---|---|---|
| `uatep registry scan` | discover + probe executables; write hash-stamped registry | UTEP-R-DIS-01/02 |
| `uatep registry report` | collisions, unverified capabilities | UTEP-R-DIS-03 |
| `uatep route --task-class X` | dry-run routing; prints DecisionTrace | UTEP-R-RT-01/02 |
| `uatep run --task-class X [-- command…]` | governed execution; structured output | UTEP-R-EX-01/02 |
| `uatep run --cancel <session>` | cancel + killpg verify | UTEP-R-EX-03 |
| `uatep evidence tail [--follow]` | hash-chained stream | NFR-12 |
| `uatep evidence verify-chain` | chain integrity check | NFR-12 |
| `uatep cache stats` | eligible hit rate | UTEP-R-OP-01, KPI-06 |
| `uatep bench --kpi UTEP-KPI-NN --reps N` | benchmark per PERFORMANCE_ENGINEERING.md | UTEP-R-Q-01 |
| `uatep kpi report` | register with baseline/target/actual separation | UTEP-R-Q-02 |
| `uatep validate-package` | run validation/validate_package.py | §12 checks |

## Exit codes

- 0 success; 2 policy denied; 3 approval required; 4 timeout (killpg confirmed); 5 gate failure (security); 6 stale registry; 1 usage error.
Exit code semantics are part of the contract (agents key off them); negative controls test each.

## Output contract

- `--json` structured mode (default for hook contexts); human table mode for terminals.
- Compression wrappers (RTK/TRS class) may reduce stdout tokens but never remove exit code, error status, or stderr summary; raw output path always printed for verification-critical classes.

## Environment

- `UTEP_CONFIG` (policy/registry paths), `UTEP_DB` (SQLite path). No secrets in env requirements.