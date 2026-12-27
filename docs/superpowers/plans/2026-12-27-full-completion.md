# 全体完了（資料更新＋local仕上げ＋運用検証ledger）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 2026-12-27 ファクトチェックで判明した資料の不一致を修正し、承認ゲートなしに実行できる残作業（M1/M2、A15 契約、O/C/P ledger と offline で可能な運用条件）を TDD で埋め、live 項目は承認パッケージとして準備する。

**Architecture:** 文書（Phase 0）→ local 仕上げ（Phase A）→ 機械可読の受入 ledger と運用検証（Phase B）→ 承認ゲート文書（Phase C 触发準備）の順。status の単一情報源は `catalog/acceptance_ledger.yaml`（新設）＋更新後の `COMPLETION_MATRIX.md` とし、CLI `acceptance status` で参照する。全完了（FINAL_ACCEPTANCE の 100%）には live 承認が必要であるかを ledger で明示し、勝手に対象外へ移さない。

**Tech Stack:** Python ≥3.12、pytest（`-o addopts='' -q`）、SQLite 永続化、argparse CLI（`src/optimizer_platform/interfaces/cli/main.py`）、optuna-venv（`/mnt/e/huggingface/tmp/opencode/optuna-venv`、optuna==5.1.0 / opik==2.5.16）。

**Spec:**
- `docs/implementation/FULL_COMPLETION_ROADMAP.md`（棚卸し・フェーズ・承認ゲート。未追跡ファイル → Task 5 でコミット判断）
- `docs/implementation/FINAL_ACCEPTANCE.md`（O01–O08 / C01–C10 / P01–P15 と集計規則: skip≠PASS、progress=検証済み÷全数）
- 本計画 §Spec-付録: 2026-12-27 ファクトチェックの不一致リストと再実行証拠（再実行不能な文脈Lost を防ぐため埋め込み）

## Global Constraints

- TDD（Red→Green）per vertical slice。skip を PASS に数えない。failed/uncertain を PASS に換算しない（AGENTS.md / VALIDATION.md）。
- evaluator、hidden tests、quality floor、operator policy を最適化・変更しない（AGENTS.md）。統計 gate の変更を伴う P06 拡張は本計画の対象外。
- 有料外部 API、credential 使用、GPU、live training、Docker、モデル download、既存 process の停止・再起動は個別承認ゲート。未承認のまま実行しない（ROADMAP §7）。
- 秘密情報を証跡・コミットに含めない。`var/` は Git 管理外。証跡は `var/runs/full-completion-20261227/RUN_LOG.md`（対象 commit、範囲、終了コード、次の一手）に記録（EXECUTION_POLICY.md）。
- `git add .` 禁止。所有ファイルを明示 stage。push/リモート書き込みはユーザー許可が必要（fetch は読み取りとして許可）。
- 一時ファイルは `/mnt/e/huggingface/tmp/opencode` 配下。同じテストを重複実行しない（SHELL_PERFORMANCE.md）。長い処理はバックグラウンド＋ログ。
- 文書更新は「再実行した証拠」だけを記載する。宣言やテスト名の存在で完了と書かない（EXECUTION_POLICY.md 完了条件）。

## Review Focus

- 文書修正が未完了項目を完了に見せないこと: ステータス変更は必ず再実行証拠（コマンド＋exit code＋日付）を引用する → Task 2/3 の検証と Task 9 ledger テストで固定。
- チェッカーが空振りで通らないこと: 意図的に壊したリンクで検出される negative test → Task 2 のテストで固定。
- ledger が証拠なし PASS を表示せず、skip を PASS に数えないこと → Task 9 のテストで固定。
- 新テストが既存の境界拒否テストを弱めないこと: 各コードタスクで full suite（448+）green を gate とする → Task 6–8, 11 の検証ステップ。
- soak・runbook 試行が既存 process や実 endpoint に触れないこと: loopback と所有プロセスのみ → Task 11/12 の制約と A14 テスト green で固定。

---

## Spec-付録: 2026-12-27 ファクトチェック結果（要約）

HEAD `6a75561e937373cabd7bd7d3dc4d64cef953e9aa` での再実行:

| 証拠 | 実測 | claims（旧文書） | 判定 |
|---|---|---|---|
| システムPython full suite | 445 passed + 3 skipped（448 collected）、exit 0 | 「270 passed, 3 skipped」 | 数値 stale |
| optuna-venv full suite | 448 passed、exit 0 | 「273 passed」 | 数値 stale |
| compileall / fake_experiment / CLI fake-demo / executable example | 全 exit 0、first/restart/rollback=0、mock_model_calls=4 | 同値 | 一致 |
| git diff --check | exit 0 | 通過 | 一致 |
| 相対リンク / YAML | 等価再実行: 39 checked / 0 missing、追跡 yaml/yml 5/5 OK | 「35/0」「4 files」、手順文書なし | 手順未文書化 |

不一致リスト（file:line、Task 対応）:
1. `docs/implementation/COMPLETION_MATRIX.md:78` 「270 passed, 3 skipped」→ 実測 445+3（Task 3）
2. `COMPLETION_MATRIX.md:78` 「273 passed」（venv）→ 実測 448（Task 3）
3. `COMPLETION_MATRIX.md:25-37` H02/H03/H09/H10/H11/H14「blocked」→ HEAD では `LocalHarnessExecutor`（`src/optimizer_platform/integrations/sandboxes/local_harness.py:37`、配線 `bootstrap/runtime.py:217`）が実装・検証済み（肯定テスト24件: `tests/unit/integrations/test_local_extended_harness.py`、`test_local_extended_harness_review.py`）。base runner の拒否境界テスト（`test_harness_capability_boundaries.py`、8件）は依然 green（Task 3）
4. `COMPLETION_MATRIX.md:48-49` A04/A05 引用 `tests/unit/integrations/test_cli_adapter.py` 不存在 → 実体 `test_cli_optimizer_adapter.py`（Task 3）
5. `COMPLETION_MATRIX.md:81` 「uncommitted」→ 6a75561 時点でコミット済み・ツリーclean（Task 3）
6. `docs/integrations/OSS_ADAPTER_STATUS.md` 証拠列 `tests/contract/integrations/optuna|opik/...` 不存在 → 実体 `optuna_contract|opik_contract`（Task 4）
7. `catalog/oss_adapters.yaml:18` contract_command が HEAD で exit 4（誤ディレクトリ）→ 同上（Task 4）
8. `COMPLETION_MATRIX.md:79` リンチ/YAML claims の手順が文書化されていない（scripts/ 空）→ Task 1 で検査スクリプト＋手順文書化

現状（コード証拠）: 41項目は REMAINING_STATUS.md 基準で complete 40 + partial 1（A15）。live 証拠はゼロ（A15 NOT_RUN、I3/I4 live 0、O/C/P 記録なし）。`migrations/` は空（.gitkeep のみ）。`tests/unit/integrations/test_live_call_policy.py` に境界テスト3件既存。M1（no-I/O monkeypatch）/M2（extended runtime E2E 証跡）は unstarted（ROADMAP §2.5）。

---

### Task 1: ベースライン確定と作業ブランチ

**Files:**
- Modify: なし（git 操作のみ）
- Test: なし

**Interfaces:**
- Consumes: なし
- Produces: 以降の全タスクの基準ブランチ名と基準 commit（`RUN_LOG.md` に記録）

- [ ] **Step 1: リモート状態を確認（読み取りのみ）**

Run: `git fetch origin && git log --oneline -1 origin/main && git branch --show-current`
Expected: origin/main の真の状態が分かる（ローカル ref `16c2718` は古い可能性あり。PR #10 merge 済みなら origin/main が 6a75561 以上になる）。fetch 不可なら「remote 未確認」と記録しローカル HEAD `6a75561` を基準にする。

- [ ] **Step 2: 基準を決定して作業ブランチを作成**

Run: `git switch -c docs/full-completion <基準>`（基準 = Step 1 の origin/main が存在し HEAD を含むなら `origin/main`、さもなくば現 HEAD `6a75561`）
Expected: ブランチ作成成功。`git status --short` は未追跡 `docs/implementation/FULL_COMPLETION_ROADMAP.md` のみ（このファイルは Task 5 で判断）。

- [ ] **Step 3: RUN_LOG にベースラインを記録**

`var/runs/full-completion-20261227/RUN_LOG.md`（新規、`var/` は Git 管理外）に対象 commit、ブランチ、範囲（本計画）、未完了条件一覧を記録。

---

### Task 2: 再実行可能な文書検査スクリプト（不一致8）

**Files:**
- Create: `scripts/check_docs.py`
- Create: `tests/unit/tools/test_check_docs.py`
- Modify: `docs/implementation/VALIDATION.md`（検査手順を追記）

**Interfaces:**
- Consumes: なし
- Produces: `scan_markdown_links(root: Path) -> tuple[int, list[str]]`（checked 数と missing リスト）、`parse_yaml_files(root: Path) -> tuple[int, list[str]]`（parsed 数と失敗リスト）、CLI: `python3 scripts/check_docs.py` → 1 行 summary、missing ありなら exit 1。Task 3–5 の検証で使用する。

- [ ] **Step 1: 失敗するテストを書く**

```python
# tests/unit/tools/test_check_docs.py
def test_broken_relative_link_is_reported(tmp_path): ...   # 壊した [x](./nope.md) を含み missing に載る
def test_valid_links_pass(tmp_path): ...                     # 実在ファイルへのリンクで missing 空
def test_yaml_parse_reports_bad_file(tmp_path): ...          # 不正 YAML で失敗リストに載る
```
テストは `scripts/check_docs.py` の関数を import して呼ぶ（`sys.path` に repo ルート追加または pytest の rootdir 設定で解決）。

- [ ] **Step 2: 失敗を確認**

Run: `PYTHONPATH=src python3 -m pytest tests/unit/tools/test_check_docs.py -o addopts='' -q`
Expected: FAIL（モジュール未定義）

- [ ] **Step 3: `scripts/check_docs.py` を実装**

追跡ファイルは `git ls-files` で列挙（`.git`、`var/`、venv を走査しない）。Markdown リンは `\[...\](target)` から http/mailto/アンカーを除外し相対パスを解決。YAML は `yaml.safe_load`。summary 形式: `links: N checked / M missing` と `yaml: N/N parsed`。

- [ ] **Step 4: テスト成功を確認**

Run: `PYTHONPATH=src python3 -m pytest tests/unit/tools/test_check_docs.py -o addopts='' -q`
Expected: PASS

- [ ] **Step 5: 実リポジトリで実行し手順を文書化**

Run: `python3 scripts/check_docs.py`
Expected: exit 0、`links: 39 checked / 0 missing` 相当（追跡 .md スコープ）、`yaml: 5/5 parsed`。結果とコマンドを `VALIDATION.md` に「文書検査」セクションとして追記。

- [ ] **Step 6: コミット**

```bash
git add scripts/check_docs.py tests/unit/tools/test_check_docs.py docs/implementation/VALIDATION.md
git commit -m "feat: add reproducible docs link/yaml checks"
```

---

### Task 3: COMPLETION_MATRIX.md の修正（不一致1–5）

**Files:**
- Modify: `docs/implementation/COMPLETION_MATRIX.md`
- Test: なし（文書。検証は再実行コマンド）

**Interfaces:**
- Consumes: Task 2 の `scripts/check_docs.py`、Spec-付録の再実行証拠
- Produces: 更新後 matrix（Task 9 ledger と Task 15 の参照元）

- [ ] **Step 1: Final verification 節の数を更新（不一致1–2）**

「270 passed, 3 skipped」→「445 passed, 3 skipped（448 collected）」、「273 passed」→「448 passed」。再実行日（2026-12-27）、コマンド、exit 0、ログパス（`/mnt/e/huggingface/tmp/opencode/fc-pytest-*.log`）を引用。旧値は「historical（7c16a99 時点）」として残す。

- [ ] **Step 2: H02/H03/H09/H10/H11/H14 のステータスを更新（不一致3）**

「blocked / deferred」→「complete（local scope）」＋証拠: `local_harness.py:37` の `LocalHarnessExecutor`、肯定テスト（`test_local_extended_harness.py:73,112,164,242,286,320,387` ほか計24件、review 13件を含む）。base runner の拒否境界（`test_harness_capability_boundaries.py` 8件 green）は「LocalSandboxRunner 単体では引き続き拒否」として注記を残す。Docker/GPU 等の live 項目は NOT_RUN のまま。

- [ ] **Step 3: A04/A05 の引用パスを修正（不一致4）**

`tests/unit/integrations/test_cli_adapter.py` → `tests/unit/integrations/test_cli_optimizer_adapter.py`（該当テスト: export roundtrip :110、malformed :60、nonzero exit :72/:99、timeout :84）。

- [ ] **Step 4: 「uncommitted」記述を current 状態に更新（不一致5）**

HEAD `6a75561` で実装・文書はコミット済み、ツリーは未追跡 ROADMAP のみ、と更新。「commit denied」の記述は historical 注記へ移動。

- [ ] **Step 5: 整合検証**

Run: `python3 scripts/check_docs.py`（exit 0）
Run: `grep -n '270 passed\|273 passed\|test_cli_adapter.py' docs/implementation/COMPLETION_MATRIX.md`
Expected: 旧しきい値の一致なし（historical 注記内の明示的言及は可）。

- [ ] **Step 6: コミット**

```bash
git add docs/implementation/COMPLETION_MATRIX.md
git commit -m "docs: sync completion matrix with 2026-12-27 re-verification"
```

---

### Task 4: OSS_ADAPTER_STATUS.md と oss_adapters.yaml のパス修正（不一致6–7）

**Files:**
- Modify: `docs/integrations/OSS_ADAPTER_STATUS.md`
- Modify: `catalog/oss_adapters.yaml`
- Test: なし

**Interfaces:**
- Consumes: Task 2 のスクリプト（YAML parse 検証）
- Produces: 修正済み contract_command（Task 9 ledger の OSS 証拠が参照）

- [ ] **Step 1: 実ディレクトリ名に修正**

`tests/contract/integrations/optuna/` → `optuna_contract/`、`opik/` → `opik_contract/` を、status doc の証拠列・Reproduction ブロック、`oss_adapters.yaml:18` の optuna `contract_command` と :29 の opik `contract_command` で置換。

- [ ] **Step 2: 修正済みコマンドを再実行して確認**

Run: `PYTHONPATH=src /mnt/e/huggingface/tmp/opencode/optuna-venv/bin/python -m pytest tests/contract/integrations/optuna_contract tests/e2e/test_optuna_executable_cli.py -o addopts='' -q`
Expected: exit 0、テスト実行あり（修正前は exit 4 "file or directory not found"）。
Run: `python3 scripts/check_docs.py` → yaml 5/5 parsed。

- [ ] **Step 3: コミット**

```bash
git add docs/integrations/OSS_ADAPTER_STATUS.md catalog/oss_adapters.yaml
git commit -m "docs: fix oss adapter contract paths to *_contract dirs"
```

---

### Task 5: status の単一情報源化と ROADMAP コミット判断（不一致8・文書間矛盾）

**Files:**
- Modify: `docs/implementation/COMPLETION_MATRIX.md`（冒頭に注意書き）
- Modify: `docs/integrations/REMAINING_STATUS.md`（必要最小の相互参照のみ）
- Modify: `docs/implementation/FULL_COMPLETION_ROADMAP.md`（未追跡 → コミット）

**Interfaces:**
- Consumes: Task 3/4 の更新後文書
- Produces: 「41項目の詳細＝REMAINING_STATUS、OSS＝catalog/status doc、集計＝ledger（Task 9）」という参照構造

- [ ] **Step 1: matrix 冒頭に読み方注記を追加**

「本 matrix は 2026-12-27 再検証で更新。41項目の現行詳細は REMAINING_STATUS.md、機械可読集計は acceptance ledger（Task 9 で新設）を正とする」と明記。REMAINING_STATUS.md:6 の「historical reference」記述と矛盾しないよう相互参照を1行追加。

- [ ] **Step 2: ユーザー確認後に ROADMAP をコミット**

`FULL_COMPLETION_ROADMAP.md` は未追跡のユーザー作成文書。本計画の spec として参照するためコミットするかローカル計画に残すかを plan review でユーザーに確認（未確認ならコミットしない）。コミットする場合:

```bash
git add docs/implementation/FULL_COMPLETION_ROADMAP.md
git commit -m "docs: add full completion roadmap"
```

- [ ] **Step 3: 検証**

Run: `python3 scripts/check_docs.py` → exit 0。

---

### Task 6: M1 — no-I/O absence テスト

**Files:**
- Create: `tests/unit/integrations/test_live_call_no_io.py`
- Test: 同ファイル

**Interfaces:**
- Consumes: `optimizer_platform.integrations.models.live_call_policy.LiveCallPolicy`（`from_mapping`、`status`）、既存 fake runner（`optimizer_platform.integrations.fakes`）
- Produces: M1 完了の証拠（ledger Task 15 が参照）

- [ ] **Step 1: 失敗するテストを書く**

```python
# test_no_io_when_policy_disabled(monkeypatch): socket.socket / socket.create_connection /
#   urllib.request.urlopen を記録用スタブに置換。LiveCallPolicy 無効設定で fake 実行を
#   完了し、I/O 試行記録が空であることを assert。
# test_validation_performs_no_io(monkeypatch): LiveCallPolicy.from_mapping の検証経路
#   （境界違反 ValueError）を呼んでも I/O が発生しないことを assert。
```
既存 `test_live_call_policy.py` の3件と重複しないこと（あれは検証ロジック、こちらは I/O absence）。

- [ ] **Step 2: 失敗を確認**

Run: `PYTHONPATH=src python3 -m pytest tests/unit/integrations/test_live_call_no_io.py -o addopts='' -q`
Expected: FAIL（インポートエラーまたはアサート失敗）

- [ ] **Step 3: 実装が必要なら最小修正**

Policy/fake に I/O が混入していなければテストのみで green になる。混入が発見された場合は I/O を呼ばない側へ最小修正（evaluator には触れない）。

- [ ] **Step 4: 成功と full suite を確認**

Run: `PYTHONPATH=src python3 -m pytest tests -o addopts='' -q`
Expected: 全パス（448+2）、skip は既存3件のまま（増やさない）。

- [ ] **Step 5: コミット**

```bash
git add tests/unit/integrations/test_live_call_no_io.py
git commit -m "test: prove no network I/O when live call policy disabled (M1)"
```

---

### Task 7: A15 — opt-in 境界分岐の網羅テスト

**Files:**
- Modify: `tests/unit/integrations/test_live_call_policy.py`
- Test: 同ファイル

**Interfaces:**
- Consumes: `live_call_policy.py` の ValueError 分岐（endpoint 必須、external は non-loopback、fixed model reference、boolean flag、明示 opt-in flag、positive budget_micro_usd、approved data scope、approval_ref、external は credential env name）
- Produces: 全分岐カバーの証拠（ledger A15 partial の範囲記述に使用）

- [ ] **Step 1: 分岐と既存テストの対応表を作り、欠落分岐を特定**

Run: `grep -n 'raise ValueError' src/optimizer_platform/integrations/models/live_call_policy.py` と既存3テストのアサークトを照合。

- [ ] **Step 2: 欠落分岐を parametrize テストで追加**

`test_live_call_policy_rejects_unsafe_boundary[<分岐名>]` として、分岐ごとに境界違反入力 → 対応する ValueError メッセージを assert。live 呼出しは行わない（validation only）。

- [ ] **Step 3: 成功と full suite を確認**

Run: `PYTHONPATH=src python3 -m pytest tests/unit/integrations/test_live_call_policy.py tests -o addopts='' -q`
Expected: 全パス。

- [ ] **Step 4: コミット**

```bash
git add tests/unit/integrations/test_live_call_policy.py
git commit -m "test: cover all LiveCallPolicy opt-in boundary branches"
```

注: A15 は live 証拠がない限り complete にならない（ROADMAP §4）。本タスクは「opt-in 契約の網羅」までであり、ledger では partial（live NOT_RUN）のまま記録する。

---

### Task 8: M2 — extended runtime candidate E2E 証跡

**Files:**
- Create: `tests/e2e/test_extended_runtime_candidate_e2e.py`
- Test: 同ファイル

**Interfaces:**
- Consumes: `LocalHarnessExecutor`（`local_harness.py:37`）、bootstrap 配線（`runtime.py:217`）、既存 e2e パターン（`tests/e2e/test_executable_cli.py`）
- Produces: M2 完了の証拠＋`var/runs/full-completion-20261227/` の実行ログ（ledger Task 15 が参照）

- [ ] **Step 1: 失敗するテストを書く**

extended surface（例: planning＋memory を有効化した完全構成 candidate）で experiment を bootstrap 経由で実行し、(a) executor が設定を適用した証拠（applied-surface metadata）、(b) 昇格または明示拒否の terminal 状態、(c) trial 重複なし、を assert。fake backend のみ使用。

- [ ] **Step 2: 失敗を確認**

Run: `PYTHONPATH=src python3 -m pytest tests/e2e/test_extended_runtime_candidate_e2e.py -o addopts='' -q`
Expected: FAIL（未実装経路のアサート失敗。import error になる場合は配線の既知制約を記録）

- [ ] **Step 3: 最小実装**

経路上の不足（例: applied-surface metadata の欠落）のみ最小修正。quality floor / evaluator / operator policy は変更しない。

- [ ] **Step 4: 成功・full suite・証跡保存**

Run: `PYTHONPATH=src python3 -m pytest tests -o addopts='' -q` → 全パス。
Run: テストまたは CLI 実行の exit code と要約を `var/runs/full-completion-20261227/RUN_LOG.md` に追記。

- [ ] **Step 5: コミット**

```bash
git add tests/e2e/test_extended_runtime_candidate_e2e.py <修正ファイル>
git commit -m "test(e2e): extended runtime candidate evidence (M2)"
```

---

### Task 9: 受入 ledger と CLI `acceptance status`

**Files:**
- Create: `catalog/acceptance_ledger.yaml`
- Create: `tests/unit/interfaces/test_acceptance_status.py`
- Modify: `src/optimizer_platform/interfaces/cli/main.py`（`integrations status` パターン: :121-123、dispatch :392）

**Interfaces:**
- Consumes: 既存の全証拠パス（matrix / REMAINING_STATUS / テストファイル）
- Produces: ledger スキーマ `{id, category: O|C|P|RHA|OSS, status: PASS|FAIL|BLOCKED|NOT_RUN, evidence: [paths], recorded_at, note}` と CLI `acceptance status`（JSON 出力、progress 算出）。status は FINAL_ACCEPTANCE の4値のみ（5番目の値を作らない）。部分达成は「別エントリへの分割＋note」で表現する。Task 10–15 の各タスクが ledger エントリを追加する。

- [ ] **Step 1: 失敗するテストを書く**

```python
# test_pass_requires_evidence: evidence 空の PASS はロード時または表示時 ValueError/拒否
# test_skip_not_counted_as_pass: status NOT_RUN/BLOCKED の項目が progress の分子に入らない
# test_progress_formula: (PASS数) / (全必須数) が FINAL_ACCEPTANCE.md:7 の式と一致
# test_cli_acceptance_status_exits_zero:  CLI 呼び出しが exit 0 と有効 JSON
```

- [ ] **Step 2: 失敗を確認**

Run: `PYTHONPATH=src python3 -m pytest tests/unit/interfaces/test_acceptance_status.py -o addopts='' -q`
Expected: FAIL

- [ ] **Step 3: ledger と CLI を実装**

`catalog/acceptance_ledger.yaml` に初期エントリ: R01–R10/H01–H16/A01–A15（REMAINING_STATUS の判定を証拠パス付きで移植。A15 は分割記録: `A15-contract` PASS（opt-in 契約テスト証拠）＋`A15-live` NOT_RUN。live 部分を含む項目は同様に「local PASS＋live NOT_RUN」へ分割し、note に範囲を明記）、OSS 8 adapter の stage、O01–O08/C01–C10/P01–P15 は現状 NOT_RUN/BLOCKED（Task 10–15 が埋める）。CLI は `integrations status` と同じ pattern（argparse subcommand + JSON print）。

- [ ] **Step 4: 成功と full suite を確認**

Run: `PYTHONPATH=src python3 -m pytest tests -o addopts='' -q` → 全パス。
Run: `PYTHONPATH=src python3 -m optimizer_platform.interfaces.cli.main acceptance status` → exit 0、progress 表示。

- [ ] **Step 5: コミット**

```bash
git add catalog/acceptance_ledger.yaml tests/unit/interfaces/test_acceptance_status.py src/optimizer_platform/interfaces/cli/main.py
git commit -m "feat: acceptance ledger and acceptance status CLI"
```

---

### Task 10: P01 — clean install 再現

**Files:**
- Modify: `catalog/acceptance_ledger.yaml`（P01 エントリ）
- Create: `var/runs/full-completion-20261227/p01-clean-install.log`（Git 管理外）

**Interfaces:**
- Consumes: Task 9 の ledger、`pyproject.toml`（version 0.1.0、dev extra）
- Produces: P01 PASS 証拠（fresh venv、lockfile 保持、再現コマンド）

- [ ] **Step 1: fresh venv で install と suite を実行**

Run: `python3 -m venv /mnt/e/huggingface/tmp/opencode/clean-install-venv && /mnt/e/huggingface/tmp/opencode/clean-install-venv/bin/python -m pip install -e '.[dev]' && cd <repo> && PYTHONPATH=src /mnt/e/huggingface/tmp/opencode/clean-install-venv/bin/python -m pytest tests -o addopts='' -q`
Expected: exit 0。設定検証（CLI `--help` と `acceptance status`）も fresh venv で実行。

- [ ] **Step 2: 証跡を記録し ledger 更新**

ログと python/pip 版、install 元（pyproject/uv.lock）を `p01-clean-install.log` に保存。ledger P01 → PASS（evidence: log パス＋再現コマンド）。skip 3件は optional 依存の既知 skip として note に記録（PASS 数に含めない）。

- [ ] **Step 3: 検証とコミット**

Run: `PYTHONPATH=src python3 -m pytest tests/unit/interfaces/test_acceptance_status.py -o addopts='' -q` → PASS。
```bash
git add catalog/acceptance_ledger.yaml
git commit -m "docs(ledger): P01 clean install verified"
```

---

### Task 11: P08 — DB backup/restore テストと migration 判定

**Files:**
- Create: `tests/integration/test_db_backup_restore.py`
- Modify: `catalog/acceptance_ledger.yaml`
- Test: 同ファイル

**Interfaces:**
- Consumes: `infrastructure/persistence/sqlite_store.py`、既存 recovery パターン（`tests/integration/test_executable_recovery.py` 15件）
- Produces: P08 の backup/restore 証拠。migration 互換は「`migrations/` 空（.gitkeep のみ）→ schema 進化前のため NOT_APPLICABLE と ledger に記録」

- [ ] **Step 1: 失敗するテストを書く**

experiment を途中まで実行 → SQLite ファイルをコピー → 元 DB を破棄 → コピーを復元して `experiment run` を再開 → (a) trial が重複しない、(b) settlement/reservation が整合、(c) 復旧後の promotion が従来どおり機能、を assert。

- [ ] **Step 2: 失敗を確認**

Run: `PYTHONPATH=src python3 -m pytest tests/integration/test_db_backup_restore.py -o addopts='' -q`
Expected: FAIL（または既存 store API とのシグネチャ不一致を記録して最小調整）

- [ ] **Step 3: 最小実装で green**

store に不足があれば read-only 復元パスなど最小APIを追加。既存テストを弱めない。

- [ ] **Step 4: 成功・full suite・ledger**

Run: `PYTHONPATH=src python3 -m pytest tests -o addopts='' -q` → 全パス。ledger P08: fault injection（既存21件）＋backup/restore（新規）を evidence に、migration 互換は NOT_APPLICABLE 理由付きで note。

- [ ] **Step 5: コミット**

```bash
git add tests/integration/test_db_backup_restore.py catalog/acceptance_ledger.yaml <修正ファイル>
git commit -m "test: db backup/restore recovery; ledger P08"
```

---

### Task 12: P12 — soak（100 fake task、基準事前固定）

**Files:**
- Create: `scripts/soak_fake.py`
- Modify: `catalog/acceptance_ledger.yaml`
- Create: `var/runs/full-completion-20261227/soak-*.log`（Git 管理外）

**Interfaces:**
- Consumes: CLI lifecycle（`experiment create/run/status`、fake backend）、Task 9 ledger
- Produces: P12 の offline soak 証拠（基準は実行前に固定）

- [ ] **Step 1: 基準を RUN_LOG に事前記録**

固定基準: 100 fake task、全 trial が terminal（duplicate dispatch 0）、budget 上限内、unknown cost は INCONCLUSIVE のまま昇格しない、rollback 1 サイクル健全。実行前に `RUN_LOG.md` へ追記（後から基準を変えない）。

- [ ] **Step 2: `scripts/soak_fake.py` を実装**

一時 DB に対し基準を満たすExperiment を作成・実行・照合し、JSON summary（task 数、terminal 数、budget 使用、違反一覧）を出力。基準未達は exit 1。既存 CLI/Store API を使用（新規 store 機能は追加しない）。

- [ ] **Step 3: 実行（バックグラウンド＋ログ）**

Run: `PYTHONPATH=src python3 scripts/soak_fake.py | tee /mnt/e/huggingface/tmp/opencode/fc-soak.log`（所要が長い場合は background＋ログ）
Expected: exit 0、summary が基準内。

- [ ] **Step 4: ledger 更新・コミット**

ledger P12 → PASS（note: 「offline fake soak。実 task/実モデルでの soak は live 承認後」。実 task soak は P05/P09 とともに gated）。
```bash
git add scripts/soak_fake.py catalog/acceptance_ledger.yaml
git commit -m "feat: fake soak harness; ledger P12 offline evidence"
```

---

### Task 13: P13 — runbook と試行

**Files:**
- Create: `docs/operations/RUNBOOK.md`
- Modify: `catalog/acceptance_ledger.yaml`

**Interfaces:**
- Consumes: 既存の復旧手順（VALIDATION.md §CLI lifecycle、flaky_server 例 :44-61）、Task 9 ledger
- Produces: P13 証拠（監視・アラート・停止手順・復旧・照合 runbook の試行記録）

- [ ] **Step 1: `RUNBOOK.md` を作成**

セクション: 監視（何を見るか: trial 状態、budget、telemetry）、アラート条件、停止手順（所有プロセスのみ。既存 process は触らない）、復旧手順（rollback、resume、open reservation の手動照合手順）、担当・エスカレーション（未定項目は「未定」と明記）。

- [ ] **Step 2: 試行を実行（loopback/fake のみ）**

Run: VALIDATION.md の flaky_server 手順（起動失敗→復旧）を実行し、停止→復旧の所要時間を記録。`var/runs/full-completion-20261227/runbook-trial.log` に保存。
Expected: 復旧成功、既存プロセスの停止なし。

- [ ] **Step 3: ledger 更新・コミット**

ledger P13 → PASS（note: 実障害対応は live 運用後）。
```bash
git add docs/operations/RUNBOOK.md catalog/acceptance_ledger.yaml
git commit -m "docs: operations runbook with trial evidence; ledger P13"
```

---

### Task 14: P14 — release manifest と CI 確認（読み取りのみ）

**Files:**
- Create: `docs/releases/MANIFEST.md`
- Modify: `catalog/acceptance_ledger.yaml`

**Interfaces:**
- Consumes: `.github/workflows/ci.yml`（test / oss-contract job）、`pyproject.toml`、`uv.lock`
- Produces: release manifest（commit、version、依存 lock、再現コマンド、環境 digest）と CI 確認記録

- [ ] **Step 1: CI 状態を確認（読み取り）**

Run: `git fetch origin && gh run list --workflow ci.yml --limit 5`（gh 未認証なら BLOCKED と理由を記録。push/dispatch は実行しない）
Expected: 最新 main/PR の required CI 成功を確認、または BLOCKED 記録。skip 監査: 既定 job の skip 3件は optional 依存（意図的、oss-contract job が充足）として manifest に明記。

- [ ] **Step 2: `docs/releases/MANIFEST.md` を作成**

HEAD commit、version 0.1.0、`uv.lock`/pyproject 依存、両 job のコマンド、再現 venv 手順、既知制限（live 未検証）を記載。

- [ ] **Step 3: ledger 更新・コミット**

ledger P14 → CI 確認結果に応じて PASS/BLOCKED。
```bash
git add docs/releases/MANIFEST.md catalog/acceptance_ledger.yaml
git commit -m "docs: release manifest and CI verification record; ledger P14"
```

---

### Task 15: P15 と残項目の ledger 充足

**Files:**
- Modify: `catalog/acceptance_ledger.yaml`
- Modify: `docs/implementation/COMPLETION_MATRIX.md`（ledger への参照1行）

**Interfaces:**
- Consumes: Task 6–14 の全証拠、Task 9 の ledger スキーマ
- Produces: 全 RHA/OSS/O/C/P エントリが 証拠付き PASS/PARTIAL/BLOCKED/NOT_RUN で埋まった ledger（FINAL_ACCEPTANCE の集計規則準拠）

- [ ] **Step 1: P15 と H surface の証拠を記入**

H01–H16 各自動表面の executor 適用証拠（肯定テストファイルと行、applied-surface metadata の証跡パス）を ledger に記録。

- [ ] **Step 2: 残項目を正直に記録（対象外に移さない）**

A15 の分割記録（contract PASS＝Task 7 証拠、live NOT_RUN）、P03/P04/P09-live BLOCKED（承認ゲート）、P06 は「既存分離 enforcement の証拠＋パラメータ事前固定」まで PASS 候補、多重比較補正と最終 test split 自動再確認は UNRESOLVED（evaluator 変更禁止の制約を note）、P07 照合 CLI は deferred（別計画）、P10 disk-full は BLOCKED（環境に制御可能なクォータなし）、P11 脆弱性 DB スキャンは BLOCKED（network 要）、lint/typecheck は NOT_RUN（リポジトリに未設定、CI は pytest）。

- [ ] **Step 3: 進捗算出と検証**

Run: `PYTHONPATH=src python3 -m optimizer_platform.interfaces.cli.main acceptance status`
Expected: progress が FINAL_ACCEPTANCE の式（skip≠PASS、live 未達で 100% にならない）と一致。

- [ ] **Step 4: コミット**

```bash
git add catalog/acceptance_ledger.yaml docs/implementation/COMPLETION_MATRIX.md
git commit -m "docs(ledger): fill P15 and remaining conditions with honest status"
```

---

### Task 16: 承認ゲートパッケージ（Phase C/D の触发条件）

**Files:**
- Create: `docs/operations/APPROVAL_GATES.md`
- Modify: `catalog/acceptance_ledger.yaml`（ゲート参照）

**Interfaces:**
- Consumes: ROADMAP §7 のゲート表、FINAL_ACCEPTANCE.md:78
- Produces: ゲートごとの承認申請テンプレート（予算・データ境界・credential 参照名・資源上限・承認者・失効日）と「承認後の次計画」基準

- [ ] **Step 1: `APPROVAL_GATES.md` を作成**

ゲート: real API 呼出し（A15/I3/P03）、credential 使用、GPU（O06/Agent Lightning）、Docker（P04/H12 container）、モデル download、既存 process 操作、network 依存スキャン（P11）。各ゲートに: 必要条件、記入すべき境界項目、現在状態 NOT_RUN、承認後に書く別計画の trigger 基準（例: 「Optuna I3 smoke 計画: 承認＋固定版＋budget 確定時点」）。

- [ ] **Step 2: 検証とコミット**

Run: `python3 scripts/check_docs.py` → exit 0。
```bash
git add docs/operations/APPROVAL_GATES.md catalog/acceptance_ledger.yaml
git commit -m "docs: approval gate package for live phases"
```

---

## 遅延項目（別計画。本計画のスコープ外）

| 項目 | 触发基準 | 次計画 |
|---|---|---|
| OSS adapter I1→I4（strands/harness2/autoharness/airbnb-aho/agent-lightning/cisco-fapo、context 圧縮候補） | 固定版 install の可否と license 確認。adapter ごとに upstream 調査 | adapter 単位の別計画（パターン: `tests/contract/integrations/<id>_contract/`、optuna/opik 参照） |
| live 実行（A15 live、Optuna/Opik I3/I4、P03/P04/P09-live） | Task 16 の承認パッケージ承認＋予算・境界確定 | live 検証計画 |
| P07 照合 CLI、P06 統計拡張、lint/typecheck 設定 | 各々の設計判断（evaluator 変更禁止の境界を含む） | 意思決定後に別計画 |
| ライセンス未確定候補（lclm NOASSERTION、rtk BUSL） | license 解決 | 取り込み判断計画 |

## 完了の正直な定義

本計画完了時点での到達見込み: 41項目は local scope で complete（A15 の live 証拠は NOT_RUN のまま）、ledger に全 O/C/P が証拠付き4値で記録され、文書 inconsistencies は解消、live ゲートは承認待ちで明示される。**FINAL_ACCEPTANCE の「100% / operationally verified」には live 承認が必要であり、本計画はそれを代替しない**（ROADMAP §8: 「41項目 98.78% は local scope の集計であり、プロジェクト全体の完了ではない」）。
