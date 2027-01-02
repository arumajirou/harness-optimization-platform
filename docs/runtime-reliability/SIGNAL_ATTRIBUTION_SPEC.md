# SIGNAL_ATTRIBUTION_SPEC (C7) — Signal Attribution
実装: `src/optimizer_platform/modules/runtime_reliability/signals.py`
記録対象: signal type / target PID / executable / unit / timestamp / attribution / requester / limitation。
journal 行 `Sent signal X to main process N (exe) on client request` を構造化記録。SIGQUIT (2026-12-31 20:00:48, 19091) と SIGTERM の区別をテストで担保。
**限界 (明記)**: journal は D-Bus 要求元を記録しない → 遡及的発行元特定には auditd が必要。auditd 設定変更は候補として分離 (本次適用なし)。過去シグナルの発行元不明は UNKNOWN (requester=None) のまま — **推測禁止**。
実測 (ROOT_CAUSE_ANALYSIS A): 2026-12-31 20:00:48 の SIGQUIT は systemd user manager が D-Bus クライアント要求を代理送信したもの。クライアント名は未記録。
