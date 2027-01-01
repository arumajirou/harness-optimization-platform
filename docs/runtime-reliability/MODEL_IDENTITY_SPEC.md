# MODEL_IDENTITY_SPEC (C1) — Unified Model Identity Registry
実装: `src/optimizer_platform/modules/runtime_reliability/identity.py`
複合識別子 = {model_id, model_sha256, adapter_sha256, adapter_composition, quantization, engine_version, context_window, kv_cache_format, gpu_offload, endpoint, runtime_config_sha256}。
identity_key = SHA256(canonical JSON, sort_keys)。
**192K 通常モデルと 512K Adapter モデルは adapter_sha256/composition/context_window で必然的に別 key。**
**モデル名だけでの同一性を判定することを禁止** — `assert_identity_match` は全フィールドの差分を列挙して `IdentityMismatch(fields)` を送出。
テスト: 192K vs 512K-adapter 別 key / 同一設定一致 / adapter sha mismatch / context mismatch / engine mismatch / 名前のみ類似は identity ではない。
