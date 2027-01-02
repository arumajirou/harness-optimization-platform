# Issue Campaign FINAL REPORT (wave0, 2027-01-03)

main=2d68dde9779a7a6b1a42ab7275b9f28f29ba3142 / branch=chore/issue-campaign-20270103

| Issue | 状態 | 根拠 |
|---|---|---|
| #33 | PARTIALLY_VERIFIED | epic; B01-B05 partial per children; design docs saved per issue |
| #34 | PARTIALLY_VERIFIED | BenchmarkSpec/Run/Observation/ArtifactRef contracts in main; targeted subset 92 passed rc=0 (2027-01-03); full TDD acceptance list not rerun |
| #35 | PARTIALLY_VERIFIED | EvalScope contract comparison not executed; fixed-dataset offline fixture not run this campaign |
| #36 | PARTIALLY_VERIFIED | AIPerf/GuideLLM contract adapters not connected; TTFT/ITL/TPS real measurement = GPU separate approval; CPU mock not run this campaign |
| #37 | PARTIALLY_VERIFIED | contracts/schemas present; EvalPlus/Inspect/Harbor/BFCL/RULER/HELMET integration not executed (CPU mock possible, not run this campaign) |
| #38 | PARTIALLY_VERIFIED | Optuna/ExperimentRunner/GatePolicy offline adapters verified (README); deps B01-B04 partial; independent judge acceptance not run |
| #53 | PARTIALLY_VERIFIED | F4 proofs f01b4f4 in main; async pipeline slices (d250bc1..cd8f492) on draft PR#59 (21ff0702, 18 commits) unmerged; OpenCode 2.6.5 API capability unconfirmed |
| #60 | PARTIALLY_VERIFIED | modules/operations/model_residency.py + gpu_lease_store.py in main; targeted subset 48 passed rc=0 (2027-01-03, issue-campaign worktree); GPU exclusivity real-hardware = separate approval |
| #61 | PARTIALLY_VERIFIED | RP-03 cwd allowlist merged in main (PR#68 a46bac6); F4 acceptance proofs f01b4f4 in main; RP-01/02/04 + A-06..A-11 full re-audit not rerun |
| #62 | PARTIALLY_VERIFIED | wave0 inventory/DAG/reconciliation delivered this campaign; merge/deploy = separate gate |

READY_TO_CLOSE=0 / PARTIALLY_VERIFIED=10 / BLOCKED=0 / FAILED=0
merge/close/judge/GPU は別承認ゲート。wave1 以降は CAMPAIGN_CHECKPOINT.json の next 順。
