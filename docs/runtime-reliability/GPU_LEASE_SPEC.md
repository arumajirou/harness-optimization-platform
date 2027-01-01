# GPU_LEASE_SPEC (C3) — GPU Lease Manager
実装: `src/optimizer_platform/modules/runtime_reliability/lease.py` (+ `protection.guarded_unload`)
- lock file: JSON {owner, pid, start_time, boot_id, expires_at}; 原子的書込 (tmp+rename)。
- acquire: 同一 boot かつ期限内なら owner 一致で renew / 他人なら LeaseHeldError。
- **boot 不一致 (前 boot のレコード) は未期限でも回収対象** — 前 boot のプロセスは現 boot に存在し得ない (2027-01-01 実測: logind 再起動で boot_id 変化)。
- 期限超過時のみ同一 boot で回収; ただし記録 process identity (pid+start+boot) が生存なら **PidReusedError (fail-closed)**。lock 破損は LeaseCorruptError。
- PID 単独でプロセス同一性を判断しない (start_time + boot_id を必須キーに)。
- lease 不明 = 操作禁止 (fail-closed)。heartbeat は現行レコードの owner/pid を再検証し、所有者が変わっていれば拒否 (judge round-1 Minor-8)。release は owner+pid 一致時のみ unlink。期限切れ lease の回収判定は **記録済み識別子** (pid+start_time+boot_id) の /proc プローブで行い、呼び出し側プロセスの生存フラグに依存しない (judge round-1 Major-1)。
- **guarded_unload (C3×C4)**: アンロードは (1) registry が idle (2) lease を保持している (lease_held=True) の両方を要求。lease_held=False は常に UnloadBlockedError (fail-closed)。
テスト: mutual exclusion / same-owner renew / stale reclaim / pid-reuse blocks / corrupt fail-closed / previous-boot reclaim / same-owner cross-boot / guarded unload。
