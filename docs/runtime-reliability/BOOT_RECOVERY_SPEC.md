# BOOT_RECOVERY_SPEC — Boot Recovery Coordinator
実装: `src/optimizer_platform/modules/runtime_reliability/boot.py`
順序: 1. Boot ID 取得 → 2. GPU Driver Health → 3. GPU Lease Integrity → 4. Basalt Health → 5. Router Health → 6. Model Identity → 7. Endpoint Readiness → 8. Client Configuration → 9. API Smoke Test。
各 step は retry 上限 (既定 2) を超えたら即 **BLOCKED** し、後続 step は実行しない (test_boot_recovery_runs_steps_in_order / test_boot_recovery_blocked_at_retry_limit / test_boot_recovery_blocked_at_router_down)。
**既存の正常なサービスを無条件に再起動しない** — coordinator は検証のみ; 再起動は operator gate。
lease 整合: 前 boot の lease レコードは回収対象 (GPU_LEASE_SPEC)。破損 lease は LeaseCorruptError → step 失敗 → BLOCKED。
実測背景: 2027-01-01 10:00:49 の logind 再起動 (ROOT_CAUSE_ANALYSIS B) の後、全 router が自動復帰した — 今後はこの順序で検証する。

## Bounded worker execution — 2027-01-02

Each check's retries run in a disposable `spawn` worker process. The parent
enforces one end-to-end deadline per check, observes cancellation, detects
worker exit without a result, and sends termination then kill to the worker's
isolated process group. Each step reports its attempt count and failure kind.
Checks must be importable and pickleable; child-local mutations are not
returned. An unlaunchable check fails closed as BLOCKED.

CPU regression tests cover success, exceptions, timeout, a permanently
blocked callback, cancellation, worker crash, cleanup, no child-process leak,
repeated timeout, and later recovery. Five measured 150 ms timeout runs took
0.1524–0.1576 seconds (maximum 0.1576 s) in this environment on the tested implementation commit.

This does not claim an absolute interruption guarantee for a process stuck in
an uninterruptible kernel state or a callback that escapes its worker process
group. Such conditions cannot be safely bounded by this Python coordinator;
F23 remains BLOCKED for a universal hard-cancellation guarantee. Production
callbacks and runtime wiring are not verified here.
