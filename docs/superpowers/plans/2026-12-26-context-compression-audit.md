# コンテキスト圧縮分離検証ハーネス実装計画

Spec: `docs/superpowers/specs/2026-12-26-context-compression-audit-design.md`

## Global constraints

- 現在のブランチ `chore/github-project-management` と既存の未追跡設計文書を保持する。commit/push/merge などの Git 操作は行わない。
- global OpenCode 設定、provider、MCP、permission、既存 plugin は変更しない。
- 今回は network/secret を必要とする command の許可経路を実装しない。runner はこのような command を reject し、該当候補を `NOT_RUN`/`INCONCLUSIVE` とする。
- `claude-mem` は persistent memory で tool-output pressure と測定対象が異なるため、共通比較の PASS/FAIL にはせず `INCONCLUSIVE` とする。将来の separate fixture を残す。
- third-party source、runtime output、secret、dataset、model weights を Git に追加しない。

## Tasks

### Task 1: measurement

- `tests/unit/integrations/test_context_compression_measurement.py` を先に作成する。
- bytes の削減率、must-keep の exact match、empty baseline、nonzero exit、timeout、output cap を検証する。
- `src/optimizer_platform/integrations/context_compression/measurement.py` を最小実装する。
- Expected: Red for missing module → Green; focused tests pass.

### Task 2: isolated runner

- `tests/unit/integrations/test_context_compression_runner.py` を先に作成する。
- `shell=False`、argument list、timeout、nonzero exit、stdout/stderr cap、HOME/XDG 分離、secret 環境変数不継承、raw output path を検証する。
- `src/optimizer_platform/integrations/context_compression/runner.py` を実装する。
- Expected: Red for missing module → Green; focused tests pass.

### Task 3: audit contract and fake E2E

- `tests/unit/integrations/test_context_compression_audit.py` と `tests/e2e/test_context_compression_audit_cli.py` を先に作成する。
- CandidateSpec、fake adapter、baseline/candidate 実行、JSON/Markdown report、`NOT_RUN`/`INCONCLUSIVE` を検証する。
- `src/optimizer_platform/integrations/context_compression/audit.py`、`fake.py`、`src/optimizer_platform/interfaces/cli/context_compression_audit.py` を実装する。
- Expected: Red for missing modules → Green; fake CLI E2E passes and writes only ignored run artifacts.

### Task 4: candidate catalog and documentation

- 固定 commit、公式 URL、SPDX/license note、capability、検証状態、未実行理由、次の操作を記録する。
- `catalog/dependencies.yaml`、`catalog/integrations.yaml`、`docs/integrations/context_compression.md` を作成する。
- Real candidate commands はソースで確認できたものだけを宣言し、未実行のまま性能主張をしない。
- Expected: catalog の8候補と状態が文書と一致する。

### Task 5: verification and run evidence

- focused tests → 全テスト → fake CLI E2E の順に実行する。
- `var/runs/context-compression-audit-20261226/` に JSON/Markdown と実行ログを保存する。
- 実候補が未実行なら、それぞれの理由と次の操作を report に残す。
- Expected: existing 93 tests plus new tests all pass; no global config changes.

## Review focus

- timeout/output cap で成功判定にならないか
- must-keep マーカーのバイト完全一致と秘密情報の report 非包含
- environment 分離と network/secret command の拒否
- fake 結果と real candidate の未実行状態を混同していないか
