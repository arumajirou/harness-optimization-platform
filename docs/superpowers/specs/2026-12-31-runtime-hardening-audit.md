# ランタイム強化 監査報告（Existing Architecture Audit）

日付: 2026-12-31 / 監査基準 SHA: `9ce8d8f`（`feat/p0-model-residency-guard-20261231`、origin/main `226920d` より9コミット先行）
作業 worktree: `feat/runtime-hardening-20261231`（基点 `9ce8d8f`）。読み取り専用監査であり、この文書の作成以外の変更なし。

## 1. GitHub 状態（source of truth）

- Open Issues: **0件**（`state:OPEN` 一覧が空）→ 重複Issue作成不要。
- Open PRs: #63（audit remediation RP-01..04、非draft、`fix/audit-rp01-rp04`）、#59、#58（draft・Hermes Desktop gateway/profile同期）、#57、#56（draft・LoRA Adapter台帳）、#52、#50。
- 本タスクと隣接する PR: **#58**（Hermes router側の provider 解決）、**#56**（adapter 台帳・SHA検査）。両者は draft のため、本設計は「参照候補」として扱い、実装を重複させない。
- 姉妹リポジトリ `arumajirou/agent_harness_engineering` は存在する（main HEAD `f61cb14`）。ローカルチェックアウトなし。本タスクの必須監査対象だが、ランタイム本体は本リポジトリに集約されている。

## 2. 既存実装インベントリ（再利用対象）

| 資産 | パス | 規模 | カバーする仕様項目 |
|---|---|---|---|
| GPUリーシング（fencing token・排他・TTL・owner検証） | [model_residency.py](../../../src/optimizer_platform/modules/operations/model_residency.py) `GpuLease` | 887行モジュール | 単一GPUライター、stale lease、所有権 |
| ライフサイクル遷移制御（one-time承認・circuit breaker・drain・原子 accounted） | 同 `TransitionController` | 〃 | 原子遷移、無限リトライ禁止、drain |
| 意図しない unload / PID置換検知 | 同 `ModelResidencyGuard`、[residency_guard.py](../../../src/optimizer_platform/integrations/models/residency_guard.py) | 107行 | 制御されたモデルアンロード禁止 |
| バウンド付きキュー（deadline・cancel・公平性） | 同 `BoundedModelQueue` | 〃 | ハンガードリーム、キャンセル分離 |
| モデル決定論的CPUテスト30件超 | [test_model_residency.py](../../../tests/unit/modules/test_model_residency.py) | — | §5の stale lease、circuit breaker、drain原子性、TTL耐性など |
| ローカルモデルサーバー起動復旧（PID sidecar・probe・launch lock） | [local_server.py](../../../src/optimizer_platform/integrations/models/local_server.py) | 203行 | readiness確認、冪等 ensure |
| サービス監視 watchdog（systemd活性・意図的停止区別・再起動予算・イベント） | [service_watchdog.py](../../../src/optimizer_platform/integrations/models/service_watchdog.py) | 200行 | 制御されない再起動ループ禁止、監査イベント |
| OpenCode トランスポート（loopback・環境変数パスワード） | [opencode_transport.py](../../../src/optimizer_platform/modules/operations/opencode_transport.py) | 79行 | OpenCode router 接続 |
| クライアント身元検証パス | [enforced_path.py](../../../src/optimizer_platform/integrations/models/enforced_path.py) | 83行 | adapter 身元競合の検知基盤 |
| 実験タスクDAG supervisor v6.2（GoalRun・checkpoint・承認ブロック） | [supervisor.py](../../../src/optimizer_platform/modules/operations/supervisor.py) | 342行 | 復旧・checkpoint パターン（モデル用には未使用） |
| CLI: `model-server ensure/watch`、`deployment promote/rollback` | [main.py](../../../src/optimizer_platform/interfaces/cli/main.py) | — | 運用手順の接口 |
| 運用 Runbook（手動チェックリスト・所有プロセスのみ停止） | [RUNBOOK.md](../../operations/RUNBOOK.md) | — | 復旧手順の既存骨格 |
| Hermes context guard プラグイン | `src/optimizer_platform/integrations/harnesses/hermes_context_guard/` | — | Hermes router 連携点 |

## 3. ギャップマトリクス（仕様 §2 の9構成要素 vs 現状）

| 仕様構成要素 | 現状 | ギャップ |
|---|---|---|
| 1. Runtime Supervisor | `supervisor.py` は実験用タスクDAG。モデル生命周期の唯一権威は未実装 | **新規**: モデル生命周期専用 supervisor（CLI入口・冪等・永続状態） |
| 2. Model Registry | `modules/registry` は実験候補版。ランタイムモデル/adapter台帳なし（PR#56 draftが隣接） | **新規**: モデル+adapter の SHA256 provenance 台帳 |
| 3. GPU Lease Manager | `GpuLease` はメモリ内・単プロセス | **拡張**: 永続ストア＋プロセス横断 fencing・stale 拒否・VRAM照合 |
| 4. Lifecycle State Machine | `TransitionController` が遷移＋承認＋breaker＋drain を所有 | States の明示的文書化と永続化の追加（設計は再利用） |
| 5. systemd Model Worker Units | `deploy/` は空。watchdog は systemd 活性を見るだけ | **新規**: unitテンプレート＋生成（実行しない・静的検証のみ） |
| 6. OpenCode Router | `opencode_transport.py` はクライアント側 | router 再起動が worker を殺さない構成の定義と検証 |
| 7. Hermes Router | context guard のみ（PR#58 draftが参照候補） | 同上（Hermes側） |
| 8. Health & Recovery Controller | watchdog（probe・予算）＋ local_server（ensure_ready） | 統合: readiness＋inference Health、モデル別 timeout、crash recovery、GPUメモリ照合 |
| 9. Audit & Evidence Collector | watchdog `_event`、telemetry（Opik sink、redaction境界） | **拡張**: ランタイム構造化イベント（JSONL）＋provenance sidecar の統一 |

## 4. 根本原因証拠マトリクス（Root Cause Evidence Matrix）

仕様の目的（意図しない unload、router 起因の worker 終了、GPU 競合、無限ハング、制御されない再起動）について、既存証拠と残存原因を対にする。

| 失敗モード | 既存の防止策（証拠） | 残存原因（未カバー） |
|---|---|---|
| 意図しないモデルアンロード | `ModelResidencyGuard.observe` が期待外れ unload を Violation として検知（test_guard_detects_unexpected_unload）。`authorize_unload` なしに unload 試行は `UnauthorizedTransition` | guard は「検知」のみで、unload 権威の統一（誰が unload を許可するか）がプロセス外にない。systemd 単位の所有権未定義 |
| Router 再起動が健康な worker を終了させる | watchdog は `intentional_stop` と異常終了を区別し、意図的停止は再起動しない（test_service_watchdog）。worker は systemd 独立単位の想定 | router 単位の依存関係（BindsTo/PartOf）規約がなく、誤った unit 作成で worker が一起停する経路が残る |
| GPU 所有権競合 | `GpuLease.acquire` は排他・token fencing・owner 検証（test_lease_concurrent_acquire_is_mutually_exclusive、release_wrong_owner_denied） | lease がメモリ内共有で、複数プロセス（routerとworker）から参照できない。永続化と cross-process fencing が必要 |
| 無限リクエストハング | `BoundedModelQueue` の deadline drop、`admit` の CancellationToken、`QueueTimeout`/`LeaseWaitTimeout`（test_queue_deadline_drop） | モデル別の startup timeout と inference health probe のモデル別設定がない |
| 制御されない再起動ループ | watchdog の `max_restarts` 予算と gave_up（test_watchdog_cli）、`TransitionController` の circuit breaker（test_circuit_breaker_opens_and_recovers） | supervisor 側の実行バックオフ（指数）と再起動の台帳統一が未実装 |
| ゾンビ/孤児プロセス | local_server の PID sidecar・launch lock、supervisor の pid 所有 stop（v6.2） | worker crash 後の lease 回收（stale lease 掃除の起動経路）が未結線 |

## 5. 結論

仕様 §3/§4 の安全性・信頼性の**中核アルゴリズムは既存**（887行の residency コア＋テスト30件超）。不足は「永続化・プロセス横断・systemd 構成・台帳・監査統一・supervisor 統合」であり、新規コアループは書かない。詳細は [設計文書](./2026-12-31-runtime-hardening-design.md) と [ADR](../../adr/)。
