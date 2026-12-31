# ADR-RH-001: ライフサイクル核心は既存 residency コアを再利用する

日付: 2026-12-31 / 状態: 承認（設計文書 §4 案Aとしてユーザー承認済み・連続実行指示）

## 決定

モデル生命周期の状態機械・GPU排他・drain・circuit breaker は [model_residency.py](../../../src/optimizer_platform/modules/operations/model_residency.py) の `TransitionController` / `GpuLease` / `ModelResidencyGuard` / `BoundedModelQueue` を中核とし、**新しい状態機械は書かない**。Runtime Supervisor はこれらを合成する調整レイヤーとして新設する。

## 理由

- 既存コアは negative control テスト30件超（stale lease、drain原子性、TTL耐性、one-time承認）で保護されており、再実装は資産と意味論の両方を失う。
- 監査で仕様 §3/§4 の中核アルゴリズムが既に存在することが確認済み（[監査報告](../../../docs/superpowers/specs/2026-12-31-runtime-hardening-audit.md) §2）。

## 帰結

- 状態遷移の追加は `TransitionController` の拡張として行い、既存テストを壊さない。
- supervisor は「承認・lease・queue・guard」の配線と永続化のみを持ち、业务判断を重複させない。
