# ADR-RH-003: systemd 所有権 — worker は独立 unit、router はworker を所有しない

日付: 2026-12-31 / 状態: 承認

## 決定

- モデル worker は **モデルごとの独立 systemd unit**（`deploy/systemd/` にテンプレート＋生成器。リポジトリ内では生成と静的検証のみ行い、実行・deploy しない）。
- Router unit（OpenCode / Hermes Desktop）は worker unit への `BindsTo` / `PartOf` / `Requires` 依存辺を **持たない**。router 再起動は worker の生命周期に影響しない。
- worker の start/stop/switch を許可するのは **Runtime Supervisor CLI のみ**。systemd 直呼びの lifecycle 操作は runbook で禁止し、許可リストで検証する。
- unit は `KillMode=mixed` かつ worker プロセスの所有PIDを sidecar に記録し、孤児化を防ぐ（既存 local_server の PID sidecar パターン）。

## 理由

- 仕様の中核要求「Router restarts MUST NOT terminate healthy model workers」は unit 依存辺の不在で構造的に保証する方がテスト可能。
- 所有権一点化は `ModelResidencyGuard.authorize_unload` の「許可された unload」意味論と整合する。

## 帰結

- 「router 再起動中も worker は loaded のまま」シナリオは fake systemd でテスト（実 systemd 不要）。
- 既存の Basalt process・router service は一切再起動しない（仕様 §8）。
