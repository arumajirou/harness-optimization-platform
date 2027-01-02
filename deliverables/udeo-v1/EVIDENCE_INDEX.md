# EVIDENCE_INDEX (udeo-v1.0, 2027-01-02)

| ID | 証跡 | 場所 | 結果 |
|---|---|---|---|
| E1 | full serial run 1 | /home/az/hop-audit/performance/udeo-20270102/ (FULL_WALL=146.85) | exit 0 |
| E2 | full serial run 2 | 同上 full_run2.log (FULL2_WALL=145.66, MAXRSS=102016KB) | exit 0 |
| E3 | full serial run 3 | 同上 full_run3.log (FULL3_WALL=145.35, 1608 collected) | exit 0 |
| E4 | xdist -n4 run 1/2 | 同上 xdist_run.log (56.28) / xdist_run2.log (XDIST2_WALL=56.65) | exit 0 |
| E5 | targeted tests/unit/modules | 同上 targeted.log (TARGETED_WALL=28.54) | exit 0 |
| E6 | collect-only | stdout: 1608 tests collected in 0.35s | exit 0 |
| E7 | tool repairs | aider --version 0.86.2 / axon --help / cgc --help / glances 4.5.5 / ruff 0.17.8 / mypy 2.5.0 / ty 1.5.0 | exit 0 each |
| E8 | gh pr view #57 #59 #65 | state=MERGEABLE (open) | exit 0 |
| E9 | disk | df: / 97%, /mnt/e 96%; du uv cache 13G | exit 0 |
| E10 | uv cache prune | lock timeout | exit 124 |

SHA: 2d68dde9779a7a6b1a42ab7275b9f28f29ba3142 (origin/main)
Branch: chore/udeo-v1-0-artifacts-20270102 (this deliverable set)