# PERFORMANCE_REPORT — Runtime Reliability Platform
CPU レベルの計測のみ:
- 新規+既存 runtime_reliability suite: 41 tests、秒未満オーダー (uv run pytest -q exit 0)。
- フル回帰: pytest -q exit 0 (2027-01-01 実測)。
- ruff: All checks passed / mypy: Success (12 source files)。
GPU ベンチ (§8: Model Load/Unload Time, TTFT, TPS, P50/P95, Long Context, Streaming, VRAM, Request Failure Rate, Recovery Time, Duplicate Load/Unnecessary Unload/Context Mismatch Count) は **NOT_RUN** — GPU 承認ゲート待ち。
比較対象 (承認後に設計): 現行 Router 構成 / 統合 Router 構成 / 通常 192K / Adapter 512K。
過去の token 削減計上 (例: RTK 93.6%) は wall-clock 計測ではない — 混同しない。

2027-01-02: no runtime performance measurement was run. The boot-order validation change does not claim load/unload, TTFT, TPS, latency, VRAM, or recovery improvement. GPU measurements remain NOT_RUN.
