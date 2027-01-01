# SPECS — MODEL_IDENTITY / GPU_LEASE / RECOVERY_STATE_MACHINE / SIGNAL_ATTRIBUTION / BOOT_RECOVERY

## MODEL_IDENTITY_SPEC (C1)
複合識別子 = {model_id, model_sha256, adapter_sha256, adapter_composition, quantization, engine_version, context_window, kv_cache_format, gpu_offload, endpoint, runtime_config_sha256}。
identity_key = SHA256(canonical JSON)。192K 通常モデルと 512K Adapter モデルは adapter_sha256/composition/context_window で必然的に別 key。**モデル名だけでの同一性判定を禁止** (assert_identity_match が全フィールド差分を列挙)。

## GPU_LEASE_SPEC (C3)
- lock file: JSON {owner, pid, start_time, boot_id, expires_at}; 原子的書込 (tmp+rename)。
- acquire: 期限内なら owner 一致で renew / 他人なら LeaseHeldError。期限超過時のみ回収; ただし記録 process identity が生存なら **PidReusedError (fail-closed)**。lock 破損は LeaseCorruptError。
- PID 単独でプロセス同一性を判断しない (start_time + boot_id を必須キーに)。
- lease 不明 = 操作禁止 (fail-closed)。heartbeat で TTL 延長。release は owner+pid 一致時のみ unlink。

## RECOVERY_STATE_MACHINE (C6)
状態: STARTING READY BUSY DRAINING UNLOADING UNLOADED LOADING VERIFYING RECOVERING FAILED BLOCKED DEGRADED。
許可遷移表は state.ALLOWED に集約 (テストで禁止遷移を検出)。復旧順序: 検知→snapshot→lease 確認→in-flight 確認→整合確認→分類→安全方法選択→承認ゲート→実行→health→API 推論→identity 一致→evidence→独立レビュー。原因不明なら停止せず BLOCKED。

## SIGNAL_ATTRIBUTION_SPEC (C7)
記録対象: signal type / target PID / executable / unit / timestamp / attribution。journal 行 `Sent signal X to main process N (exe) on client request` を構造化。
**限界 (明記)**: journal は D-Bus 要求元を記録しない → 遡及的発行元特定には auditd が必要。auditd 設定変更は候補として分離 (本次適用なし)。過去シグナルの発行元不明は UNKNOWN のまま — 推測禁止。

## BOOT_RECOVERY_SPEC
順序: Boot ID → GPU Driver → Lease Integrity → Basalt Health → Router Health → Model Identity → Endpoint → Client Config → API Smoke。retry 上限超過で BLOCKED (無制限再試行禁止)。既存の正常サービスを無条件再起動しない。