# Runtime Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans（本セッション内実装）でタスクごとに実装する。ステップは checkbox（`- [ ]`）形式。

**Goal:** Router 再起動が健康なモデル worker を終了させない、supervisor 一点権威・fencing 付き永続 lease・決定論的 CPU テスト付きのローカル LLM ランタイムを既存 residency コア上に構築する。

**Architecture:** 既存 `ResidencyController`/`GpuLease`/`TransitionController`/`ModelResidencyGuard`（[model_residency.py](../../../src/optimizer_platform/modules/operations/model_residency.py)）を中核 reused とし、その外側に Model Registry・永続 lease store・systemd 所有権規約・Health/Recovery・監査 collector・CLI を合成する（[設計文書](../specs/2026-12-31-runtime-hardening-design.md)・[ADR-RH-001](../../../adr/2026-12-31-RH-001-reuse-residency-core.md)）。

**Tech Stack:** Python ≥3.12、stdlib中心の domain、SQLite永続化（既存 migration パターン）、pytest＋FakeClock、systemd unit テンプレート（静的検証のみ）。

**Spec:** [2026-12-31-runtime-hardening-design.md](../specs/2026-12-31-runtime-hardening-design.md)（監査: [audit](../specs/2026-12-31-runtime-hardening-audit.md)）

## Global Constraints

- Ubuntu 26.04 / RTX 5070 Ti 16GB / Basalt v0.12.0 / Hermes Desktop / OpenCode。GPU実機検証・ベンチマーク禁止（承認ゲート）。
- 既存 Basalt process・router service の停止/再起動禁止。driver・モデルファイル・DB内容の変更禁止。
- CPU最大8並列（`BoundedModelQueue(maxsize=8)` 既定）、GPU最大1 active worker（`GpuLease(exclusive=True)` 既定）。
- 無関係 GPU プロセスを kill しない。秘密情報を証跡・設定・イベントに残さない。
- domain は SDK/DB/systemd 非依存。テストは CPU・決定論的（FakeClock・fake systemd・fake process・fake nvidia-smi）。
- **commit/push は明示承認まで行わない**（spec §7）。各タスクの証拠は `var/runs/runtime-hardening-20261231/RUN_LOG.md` と変更不能の出力に記録。
- テスト実行命令: `PYTHONPATH=src uv run pytest <path> -q`（worktree ルートで）。

## Review Focus（仕様が悪意入力を書き切れない点 → 所有タスクのテスト）

1. `ensure_model` の同時二重呼び出し（duplicate load）→ T4 の冪等テスト。
2. supervisor クラッシュ後に残る stale lease / 孤児 worker → T5 の recovery sweep テスト。
3. router 設定が worker unit を直接参照し supervisor をバイパス → T6 の構造検査テスト。
4. 長推論中に switch/drain が走る（in_use lease の TTL 耐性）→ T5 の既存パターン拡張テスト。
5. 監査ログ書込失敗が lifecycle を塞がないが status に報告される → T8 のテスト。

## 依存 DAG

```text
T1(registry) ─┬─> T4(supervisor core) ─┬─> T5(recovery/backoff/VRAM) ─┐
T2(lease store)─┤                      ├─> T7(health controller)      ├─> T9(CLI+docs+e2e)
T3(state store)─┘                      └─> T8(audit collector) ───────┘
                         T6(systemd units+router isolation) ──────────┘（T4の fake systemd と並列可）
```

---

### Task 1: Model Registry（domain）

**Files:**
- Create: `src/optimizer_platform/modules/operations/model_registry.py`
- Test: `tests/unit/modules/test_model_registry.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) AdapterEntry(name: str, sha256: str)`
  - `@dataclass(frozen=True) ModelEntry(name: str, sha256: str, vram_mib: int, startup_timeout_seconds: float, adapters: tuple[AdapterEntry, ...] = ())`
  - `class RegistryError(ValueError)`
  - `class ModelRegistry:` `.register(entry: ModelEntry) -> None`（重複名・空sha256・vram_mib<=0・timeout<=0 は RegistryError）、`.get(name) -> ModelEntry | None`、`.verify(name, observed_sha256: str) -> bool`、`.list() -> tuple[ModelEntry, ...]`、`.adapter_conflicts() -> list[tuple[str, str, str]]`（同名 adapter の sha 不一致）

- [ ] **Step 1: 失敗テストを書く** — `test_register_and_get`、`test_duplicate_name_rejected`、`test_invalid_entry_rejected`（空sha/vram 0/timeout 0 各パラメータ）、`test_verify_sha_mismatch`、`test_adapter_conflict_detected`（同名 adapter・別 sha → `adapter_conflicts()` に1件）。
- [ ] **Step 2: `PYTHONPATH=src uv run pytest tests/unit/modules/test_model_registry.py -q`** → FAIL（ModuleNotFoundError）を確認。
- [ ] **Step 3: 実装** — 純標準ライブラリのみ。register は immutable copy（tuple）、list は挿入順。
- [ ] **Step 4: テスト green** を確認し、結果を RUN_LOG に記録。

---

### Task 2: 永続 GPU lease store（port + SQLite 実装）

**Files:**
- Create: `src/optimizer_platform/modules/operations/gpu_lease_store.py`（protocol `LeaseStore` と domain 側 lease record）
- Create: `src/optimizer_platform/infrastructure/persistence/lease_store.py`（SQLite 実装）
- Test: `tests/unit/modules/test_gpu_lease_store.py`、`tests/integration/test_lease_store_sqlite.py`

**Interfaces:**
- Consumes: 既存 `GpuLease`/`Lease`/`LeaseDenied`（model_residency.py）— **書き換えない**。
- Produces:
  - `@dataclass LeaseRecord(token: int, model: str, vram_mib: int, owner: str, expires_at: float, in_use: bool, epoch: int)`
  - `class LeaseStore(Protocol)`: `load() -> list[LeaseRecord]`、`put(record) -> None`、`delete(token, epoch) -> bool`（epoch 不一致は False）、`next_epoch() -> int`、`takeover_stale(now) -> list[LeaseRecord]`（期限切れを回収して返す）
  - `class PersistentGpuLease:` `__init__(store: LeaseStore, budget_mib, ttl_seconds, clock)`、`acquire(model, vram_mib, *, owner, wait_seconds=None) -> Lease`（store 経由。stale epoch の renew/release/set_in_use は `LeaseDenied`）、`renew(token)`、`release(token, *, owner=None)`、`set_in_use(token, in_use, *, owner=None)`、`active() -> dict[int, Lease]`

- [ ] **Step 1: 失敗テスト** — unit（fake in-memory store）: `test_acquire_persists_record`、`test_stale_epoch_release_denied`、`test_takeover_stale_removes_expired`。integration（tmp SQLite・2インスタンス共有）: `test_two_supervisors_mutually_exclusive`、`test_recovery_loads_unexpired_lease`。
- [ ] **Step 2: 失敗確認**（両ファイル）。
- [ ] **Step 3: 実装** — SQLite は `var/db/` 既定パスを注入、migration パターンは [sqlite_store.py](../../../src/optimizer_platform/infrastructure/persistence/sqlite_store.py) に従う。原子置換は使わずトランザクションでよい（store 内）。
- [ ] **Step 4: green＋RUN_LOG 記録。**

---

### Task 3: Runtime 状態ストア＋ Lifecycle 状態機械

**Files:**
- Create: `src/optimizer_platform/modules/operations/runtime_state.py`
- Test: `tests/unit/modules/test_runtime_state.py`

**Interfaces:**
- Produces:
  - `LifecycleState(str, Enum)`: `ABSENT, LOADING, READY, IN_USE, DRAINING, FAILED`
  - `VALID_TRANSITIONS: dict[LifecycleState, frozenset[LifecycleState]]`（ABSENT→LOADING、LOADING→READY|FAILED、READY→IN_USE|DRAINING|ABSENT、IN_USE→READY|FAILED、DRAINING→ABSENT、FAILED→LOADING|ABSENT）
  - `class InvalidTransition(Exception)`
  - `@dataclass RuntimeState:` `resident_model: str | None`、`phase: LifecycleState`、`lease_token: int | None`、`lease_epoch: int | None`、`restart_counts: dict[str, int]`、`last_error: str | None`
  - `class RuntimeStateStore:` `__init__(path: Path)`、`load() -> RuntimeState`（不在なら既定）、`save(state) -> None`（tmp+os.replace 原子置換）、`transition(state, to) -> RuntimeState`（不正遷移は InvalidTransition、保存してから返す）

- [ ] **Step 1: 失敗テスト** — `test_valid_path`（ABSENT→LOADING→READY→IN_USE→READY→ABSENT）、`test_invalid_transition_rejected`（ABSENT→READY 等）、`test_save_is_atomic_and_reloadable`（再ロードで一致）、`test_restart_counts_persist`。
- [ ] **Step 2: 失敗確認。**
- [ ] **Step 3: 実装** — JSON 直列化、原子的置換は [supervisor.py](../../../src/optimizer_platform/modules/operations/supervisor.py) の checkpoint パターン。
- [ ] **Step 4: green＋RUN_LOG。**

---

### Task 4: Runtime Supervisor コア（唯一の生命周期権威）

**Files:**
- Create: `src/optimizer_platform/modules/operations/runtime_supervisor.py`
- Test: `tests/unit/modules/test_runtime_supervisor.py`
- Modify: `tests/unit/modules/test_model_residency.py` は触らない（core 不変）。

**Interfaces:**
- Consumes: T1 `ModelRegistry`、T2 `PersistentGpuLease`/`LeaseStore`、T3 `RuntimeStateStore`、既存 `ResidencyController`（合成利用）、T6 の `FakeSystemd`（テスト用注入）。
- Produces:
  - `class SupervisorError(ValueError)`
  - `@dataclass Protocol WorkerControl:` `start(unit) -> None`、`stop(unit) -> None`、`is_active(unit) -> bool`（実装: systemd 呼び出し / テスト: FakeSystemd）
  - `class RuntimeSupervisor:` `__init__(registry, lease, state_store, workers: WorkerControl, *, clock, breaker_threshold=5, breaker_cooldown_seconds=60.0, drain_timeout_seconds=30.0)`
  - `.ensure_model(name) -> str`（冪等: 同一要求の連続呼び出しで worker 二重起動しない。LOADING 中の重複は既存 token を返す）
  - `.stop_model(name) -> str`、`.switch_model(to) -> str`（one-time 承認なしは `TransitionDenied`）、`.status() -> dict`、`.begin_drain()/.drain(timeout)`（ResidencyController.drain 委譲）

- [ ] **Step 1: 失敗テスト** — `test_ensure_idempotent_under_concurrency`（スレッド2From同一 model → start 1回）、`test_router_restart_keeps_worker_active`（FakeSystemd で router unit のみ再起動 → `is_active(worker_unit)` は True のまま・state 不変）、`test_concurrent_requests_two_workloads`（hermes/opencode の request_id で dispatch 双方が成功）、`test_switch_requires_approval`、`test_duplicate_load_request_rejected`。
- [ ] **Step 2: 失敗確認。**
- [ ] **Step 3: 実装** — supervisor は lifecycle 操作を `ensure/stop/switch/drain` のみ公開。WorkerControl 以外から unit 操作する経路を作らない。
- [ ] **Step 4: green＋RUN_LOG。**

---

### Task 5: Recovery・バックオフ・VRAM 照合

**Files:**
- Modify: `src/optimizer_platform/modules/operations/runtime_supervisor.py`
- Test: `tests/unit/modules/test_runtime_supervisor_recovery.py`

**Interfaces:**
- Consumes: T2 `takeover_stale`、T3 `restart_counts`、既存 `CircuitBreaker`。
- Produces:
  - `.recover() -> dict`（起動時: stale lease 回収→孤児 worker 検出（PID sidecar 照合）→state 復元。結果を `{"recovered_leases": int, "orphan_units": list[str], "state_restored": bool}` で返す）
  - `.backoff(model) -> float`（指数・上限 `max_backoff_seconds=300`・`max_restarts` 到達で `SupervisorError`、gave_up は state に記録）
  - `.reconcile_vram(sampled_mib: int) -> bool`（registry vram と lease 予算の照合。fake sampler 入力で判定）

- [ ] **Step 1: 失敗テスト** — `test_recover_sweeps_stale_lease`、`test_recover_detects_orphan_worker`、`test_backoff_caps_and_gives_up`、`test_vram_mismatch_detected`、`test_in_use_lease_survives_switch`（既存 test_item_c パターンの supervisor 経由版）、`test_sigquit_worker_triggers_recovery`（FakeProcess のシグナル記録で検証。実 kill はテスト所有プロセスのみ）。
- [ ] **Step 2: 失敗確認 → Step 3: 実装 → Step 4: green＋RUN_LOG。**

---

### Task 6: systemd unit テンプレート＋ router 分離の構造検査

**Files:**
- Create: `deploy/systemd/model-worker@.service`、`deploy/systemd/opencode-router.service`、`deploy/systemd/hermes-router.service`、`deploy/systemd/README.md`
- Create: `scripts/gen_systemd_units.py`（テンプレート検証＋変数展開）
- Test: `tests/unit/tools/test_systemd_units.py`

**Interfaces:**
- Produces: `validate_units(path) -> list[str]`（違反行）、制約: router unit に worker への `BindsTo|PartOf|Requires|Wants` 辺なし、worker unit に `KillMode=mixed`、lifecycle 操作は `runtime` CLI のみ（runbook 記載）。

- [ ] **Step 1: 失敗テスト** — `test_router_units_have_no_worker_dependency`、`test_worker_unit_killmode`、`test_template_expansion`。
- [ ] **Step 2: 失敗確認 → Step 3: テンプレート＋検証器実装（実行・deploy はしない） → Step 4: green＋RUN_LOG。**

---

### Task 7: Health & Recovery Controller（readiness + inference probe + timeout）

**Files:**
- Create: `src/optimizer_platform/integrations/models/health.py`
- Test: `tests/unit/integrations/test_model_health.py`

**Interfaces:**
- Consumes: T1 `ModelEntry.startup_timeout_seconds`、既存 [local_server.py](../../../src/optimizer_platform/integrations/models/local_server.py) の probe パターン。
- Produces: `class HealthChecker:` `__init__(registry, *, probe_readiness: Callable[[str], bool], probe_inference: Callable[[str], bool], sleep: Callable[[float], None])`、`.wait_ready(model) -> bool`（モデル別 timeout・超過で False）、`.check(model) -> dict`（`{"readiness": bool, "inference": bool}`）、`.probe_failure_counts() -> dict[str, int]`（CircuitBreaker 入力度）。

- [ ] **Step 1: 失敗テスト** — `test_per_model_startup_timeout`、`test_ready_but_inference_down`、`test_timeout_exceeded_returns_false`（FakeClock/sleep 注入で即時）、`test_failure_count_feed_breaker`。
- [ ] **Step 2-4: 失敗確認→実装→green＋RUN_LOG。**

---

### Task 8: Audit & Evidence Collector

**Files:**
- Create: `src/optimizer_platform/modules/operations/runtime_audit.py`
- Test: `tests/unit/modules/test_runtime_audit.py`

**Interfaces:**
- Produces: `class RuntimeAuditor:` `__init__(path: Path)`、`.emit(kind: str, *, model: str | None = None, owner: str | None = None, epoch: int | None = None, sha256: str | None = None, result: str = "ok", **fields) -> None`（JSONL 1行追記。`password|token|secret` を含むキーは値を `"REDACTED"` に）、`.events() -> list[dict]`、`.write_failures -> int`（書込失敗は emit を塞がない）。`class ProvenanceSidecar:` `.write(model_sha: str, verify_command: str) -> Path`。

- [ ] **Step 1: 失敗テスト** — `test_event_persisted_jsonl`、`test_concurrent_emits_no_interleaving`（スレッド8→各行が有効JSON）、`test_secret_fields_redacted`、`test_write_failure_counted_not_raised`（read-only dir）、`test_sidecar_contains_sha`。
- [ ] **Step 2-4: 失敗確認→実装→green＋RUN_LOG。**

---

### Task 9: CLI 統合・Runbook 拡張・検証レポート・e2e

**Files:**
- Modify: `src/optimizer_platform/interfaces/cli/main.py`（`runtime` サブグループ: `status|ensure|stop|switch|recover|audit`）
- Modify: `docs/operations/RUNBOOK.md`（ランタイム強化節: 復旧/ロールバック手順）
- Create: `docs/operations/RUNTIME_SECURITY_AUDIT.md`（権限・秘密情報・kill 範囲監査）
- Create: `var/runs/runtime-hardening-20261231/VERIFICATION.md`（テンプレート。実行済み検査・SHA・終了コード・残リスクを記載）
- Test: `tests/e2e/test_runtime_cli.py`

**Interfaces:**
- Produces: CLI は supervisor の `ensure/stop/switch/recover/status/audit` のみ呼ぶ。fake backend（既存 fake パターン）で e2e。

- [ ] **Step 1: 失敗テスト** — `test_cli_status_fake`、`test_cli_ensure_then_stop`、`test_cli_recover_after_state_written`。
- [ ] **Step 2-3: 実装（CLI→docs→VERIFICATION テンプレート）→ Step 4: green＋RUN_LOG。**
- [ ] **Step 5: 全 스위트回帰** `PYTHONPATH=src uv run pytest -q`（既存テスト無劣化を確認。完了基準は [COMPLETION_MATRIX](../../../implementation/COMPLETION_MATRIX.md) 手法に従い CPU 範囲のみ VERIFIED  declarable）。

---

## 仕様 §5 シナリオ → タスク対応表

| シナリオ | タスク |
|---|---|
| Router restart while model remains loaded | T4 |
| Concurrent requests (Hermes + OpenCode) | T4 |
| Duplicate model load requests | T4 |
| Stale GPU leases | T2, T5 |
| Worker crashes / SIGTERM·SIGKILL·SIGQUIT | T5 |
| Client disconnections / cancellation isolation | T4（既存 queue cancel 再利用） |
| Long-running inference | T5（in_use TTL 耐性） |
| Model switching | T4, T5 |
| Adapter identity conflicts | T1（conflicts）＋既存 alias/fingerprint テスト |
| Context cache incompatibility | 既存 `AliasMismatch`/fingerprint テストを registry 検証に接続（T1/T4） |
| VRAM exhaustion | T2（budget）＋T5（reconcile） |
| Recovery after supervisor restart | T3（state）＋T5（recover） |
