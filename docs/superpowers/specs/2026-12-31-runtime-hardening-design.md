# ランタイム強化 設計文書（Target Architecture & Design）

日付: 2026-12-31 / 監査: [2026-12-31-runtime-hardening-audit.md](./2026-12-31-runtime-hardening-audit.md) / 基準 SHA: `9ce8d8f`
対象: Ubuntu 26.04、RTX 5070 Ti 16GB、Basalt v0.12.0、Hermes Desktop、OpenCode のローカル LLM ランタイム。

## 1. 意図と Why

Router（OpenCode / Hermes Desktop）の再起動や障害が、健康なモデル worker を巻き添えで終了させない。モデル生命周期の操作権を **Runtime Supervisor 一点**に収束させ、GPU 所有権を fencing token 付きの永続 lease で排他する。復旧はCheckpoint付きで再開可能にする。

## 2. ゴール / ンゴール / アンチゴール

- ゴール: 仕様 §2 の9構成要素を、既存 residency コア（`GpuLease`/`TransitionController`/`ModelResidencyGuard`/`BoundedModelQueue`）の拡張として実装。CPUテストで決定論的に検証。
- ンゴール: GPU実機での検証（別承認ゲート）、Basalt/モデルファイル自体の変更、既存 process の停止・再起動、driver 変更、モデル download、DB内容変更、本番 deploy、GPUベンチマーク。
- アンチゴール: 実験用 `supervisor.py`（GoalRun DAG）の書き換え、評価器・品質下限・オペレータ方針の最適化、秘密情報の証跡残存。

## 3. 制約

- domain ロジックは SDK・DB・systemd から独立（[AGENTS.md](../../../AGENTS.md) の依存規則、[DIRECTORY_STRUCTURE.md](../../architecture/DIRECTORY_STRUCTURE.md)）。
- 既存の動作中 Basalt process と Adapter 資産を保存。無関係な GPU process を kill しない。
- `var/` は git 対象外。永続ストアは `var/db/` 配下を既定にする（設定で差し替え可能）。
- GitHub Rules: feature branch のみ、merge/push/commit は明示承認必須。workflow 実行も承認必須。

## 4. 採用しなかった案（Approaches）

| 案 | 内容 | 弃理由 |
|---|---|---|
| A（採用） | 既存 residency コアを「永続化＋プロセス横断」まで拡張し、systemd 単位で router/worker を分離 | 中核アルゴリズムと30件超のテストが既に存在。新規コアループは重複と乖離を生む |
| B | 外部オーケストレータ（コンテナ基盤やサードパーティのモデルランナー管理）を導入 | 依存追加と契約未検証（catalog 規則违反）。16GB単一GPUのローカル構成に過剰 |
| C | ランタイム専用daemonを新設し core を書き換える | 既存 `TransitionController` の承認/drain/breaker 意味論の再実装リスク。negative control テストの資産を失う |

## 5. ターゲットアーキテクチャ（仕様 §2 → リポジトリ）

```text
┌ OpenCode Router ┐   ┌ Hermes Router ┐        ← 独立 systemd unit。worker を所有しない
│ opencode_transport│  │ hermes (context guard) │     再起動しても worker に依存辺がない
└───────┬────────┘   └───────┬────────┘
        │ HTTP (loopback)    │
┌───────▼────────────────────▼───────────────────────────────┐
│ Runtime Supervisor（唯一の生命周期権威・CLI）                │
│  modules/operations/runtime_supervisor.py（新規）           │
│   - Model Lifecycle State Machine: TransitionController 拡張│
│   - GPU Lease Manager: GpuLease + 永続ストア                │
│   - Health & Recovery: watchdog/local_server 統合           │
│   - Audit: 構造化イベント JSONL + provenance sidecar        │
└───────┬────────────────────────────────────────────────────┘
        │ systemd start/stop（所有は supervisor のみ）
┌───────▼────────────────────────────────────────────────────┐
│ Model Worker Units（独立 systemd unit・モデルごと）          │
│  deploy/systemd/ テンプレート＋生成（静的検証のみ・実行せず） │
│  Basalt worker / Hermes worker … 単一GPUライター            │
└────────────────────────────────────────────────────────────┘
        Model Registry（新規・modules/operations/model_registry.py）:
        モデル+adapter の SHA256 provenance、VRAM budget、startup timeout
```

配置規則: domain は `modules/operations/`（依存規則に従い標準ライブラリ中心）、永続化は `infrastructure/persistence/`、systemd テンプレートは `deploy/systemd/`、CLI は `interfaces/cli/main.py` への.subcommand追加、文書は `docs/operations/`。

## 6. 安全性 → 実装マッピング

| 仕様要求 | 実装手段（既存→拡張） |
|---|---|
| 単一GPUライター / GPU最大1 active worker | `GpuLease.acquire` 排他 → **永続ストア化**でプロセス横断に |
| Fencing token / stale lease 操作禁止 | 既存 int token・owner検証 → lease 取得時に epoch を発行し、store 書換時に token 不一致を拒否 |
| CPU最大8並列 | `BoundedModelQueue(maxsize)` の設定既定値（既存） |
| 制御されない unload 禁止 | `ModelResidencyGuard.authorize_unload` を supervisor の一時的操作に限定 |
| 無限リトライ禁止 | watchdog `max_restarts`＋circuit breaker＋指数バックオフ（supervisor 側で新規、上限は設定） |
| 孤児プロセス禁止 | PID sidecar（local_server 既存）＋ lease owner 照合＋systemd `KillMode` 規約 |
| 検証なしの設定変更禁止 | registry は SHA256 一致を検証してから lifecycle 操作を許可（不一致は `AliasMismatch` 系で拒否） |
| アトミック遷移・冪等 start/stop | `TransitionController` の原子 accounted（既存）＋ supervisor の state ファイル原子的置換（supervisor.py の checkpoint パターン再利用） |
| リクエスト重複排除 | `RequestAttribution`＋キューの request_id 検索（既存 `_find`） |
| readiness/inference health | `local_server._probe`（readiness）＋新設 inference probe（モデル別 timeout） |
| graceful draining | `ResidencyController.drain`（既存） |
| キャンセル分離 | `BoundedModelQueue.cancel`＋CancellationToken（既存） |
| VRAM 照合 | 新設: registry の vram_mib と lease 予算・実測の突合（CPUテストは fake nvidia-smi 出力） |
| provenance | registry の model/adapter SHA256（新設。PR#56 の台帳方向を参照するが重複実装しない） |
| 永続監査ログ | watchdog `_event` 形式の構造化 JSONL を supervisor 全体へ統一（redaction 境界は telemetry 既存方針） |

## 7. テスト戦略（CPU ファースト）

- すべて決定論的: `FakeClock`（既存パターン）、fake systemd 活性（`systemd_is_active` を注入）、fake プロセス（PID/kill 記録）、fake nvidia-smi。
- 仕様 §5 の13シナリオは slice 対応で tests/unit/modules と tests/integration に配置（対応表は [計画](../plans/2026-12-31-runtime-hardening.md)）。
- GPU 実機検証は**行わない**（承認ゲート）。実機未検証の項目は検証レポートで NOT_EXECUTED と明示。

## 8. 未決（ビルダー判断として記録）

- 永続ストアの実体: SQLite（既存 `sqlite_store` パターン）を既定、JSONL イベントは別ファイル。→ [ADR-RH-002](../../adr/2026-12-31-RH-002-persistent-store.md)
- router 側への lease 参照は HTTP ではなく supervisor CLI 経由（router は lifecycle を呼ばない）。
- Hermes 側の詳細は PR#58（draft）への参照として置き、マージ依存にしない。
