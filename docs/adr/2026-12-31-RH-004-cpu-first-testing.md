# ADR-RH-004: テストはCPU決定論的・GPU検証は承認ゲート

日付: 2026-12-31 / 状態: 承認

## 決定

- 全テストは CPU・fake（FakeClock、fake systemd 活性、fake プロセス、fake nvidia-smi）で決定論的に書く。既存 `tests/unit/modules/test_model_residency.py` の FakeClock パターンを踏襲。
- GPU 実機テスト・ベンチマークは行わない（仕様 §5/§8）。実機未検証項目は検証レポートで `NOT_EXECUTED` と明示し、CPUのみで production ready を宣言しない（仕様 §10）。

## 理由

- 仕様は「isolated CPU tests first」「unapproved GPU tests 禁止」を明示。
- 既存テスト群が CPU 決定論的で green なため、同じ流儀を維持すれば回帰検出が安価。

## 帰結

- SIGKILL/SIGQUIT などのシナリオは fake プロセスの信号記録で検証し、実プロセス kill はテスト内で開始した自己的プロセスのみに限定。
