# BOOT_RECOVERY_SPEC — Boot Recovery Coordinator
実装: `src/optimizer_platform/modules/runtime_reliability/boot.py`
順序: 1. Boot ID 取得 → 2. GPU Driver Health → 3. GPU Lease Integrity → 4. Basalt Health → 5. Router Health → 6. Model Identity → 7. Endpoint Readiness → 8. Client Configuration → 9. API Smoke Test。
各 step は retry 上限 (既定 2) を超えたら即 **BLOCKED** し、後続 step は実行しない (test_boot_recovery_runs_steps_in_order / test_boot_recovery_blocked_at_retry_limit / test_boot_recovery_blocked_at_router_down)。
**既存の正常なサービスを無条件に再起動しない** — coordinator は検証のみ; 再起動は operator gate。
lease 整合: 前 boot の lease レコードは回収対象 (GPU_LEASE_SPEC)。破損 lease は LeaseCorruptError → step 失敗 → BLOCKED。
実測背景: 2027-01-01 10:00:49 の logind 再起動 (ROOT_CAUSE_ANALYSIS B) の後、全 router が自動復帰した — 今後はこの順序で検証する。
