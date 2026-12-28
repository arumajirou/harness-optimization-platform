# Release manifest — optimizer-platform 0.1.0

Task 14（P14）産物。本ファイルの全値は 2026-12-28 に実測・実ファイル由来（宣言なし）。
証跡ログは `var/runs/full-completion-20261227/RUN_LOG.md`（Git 管理外、Task 14 セクション）。

## 対象リビジョン

- worktree branch: `docs/full-completion`（**未 push** — origin に存在しない）
- ベース HEAD（本 manifest コミット直前）: `fe279f934e6a364d368a619bd342a3b840ffa74e`
  （`docs: operations runbook with trial evidence; ledger P13`）
- origin/main（`git fetch origin` 後、exit 0）: `adc3bc9285aecd106c7dfe0ea5b02499d7b7a30a`
  （`Merge pull request #11 from arumajirou/feature/local-extended-harness-executors`）
- 注意: 本 manifest 自身のコミットは上記ベース HEAD の上に在る（コミット SHA は
  コミット前に確定できないため記録しない）。

## version と依存（実測）

- version: `0.1.0`（[pyproject.toml](../../pyproject.toml) `[project] version`、行 7）
- requires-python: `>=3.12`（pyproject.toml）
- runtime 依存: `PyYAML>=6`（pyproject.toml `[project] dependencies`）
- optional extras（pyproject.toml `[project.optional-dependencies]`）:
  - `dev`: `pytest>=8`
  - `optuna`: `optuna==5.1.0`（固定）
  - `opik`: `opik==2.5.16`（固定）
  - `oss`: `optuna==5.1.0` + `opik==2.5.16`
- lockfile: [uv.lock](../../uv.lock) — `version = 1`、`revision = 3`、
  `requires-python = ">=3.12"`、`[[package]]` エントリ 56 件（`grep -c` 実測）。
  pip install 再現は uv.lock を使わない（P01 clean install 証跡と同一方針）。
- digest（2026-12-28 実測 sha256sum）:
  - pyproject.toml: `0cea88b1fb1c8adcbb120a256bb58ff211ea2790c58dac5e8e9cf741facff671`
  - uv.lock: `2fa71029736fb0e4b6c4f7f7a8699de9dee0a25f86e2db04f0884892361c77fb`
  - 両ファイルは Task 10 P01 証跡（HEAD `f5bf87f` 時点）と同一 digest（変化なし）。

## CI 定義とコマンド（[.github/workflows/ci.yml](../../.github/workflows/ci.yml) 引用）

- trigger: `pull_request` と `workflow_dispatch` のみ（main push では実行されない —
  `gh run list --branch main --limit 5` が空である実測と整合）。
- job `test`（ubuntu-latest、timeout 15min、Python 3.12）:
  - install: `python -m pip install --upgrade pip` → `python -m pip install -e '.[dev]'`
  - run: `PYTHONPATH=src python -m pytest tests -o addopts='' -q`
- job `oss-contract`（ubuntu-latest、timeout 20min、Python 3.12）:
  - install: `python -m pip install --upgrade pip` → `python -m pip install -e '.[dev,optuna,opik]'`
  - run: `PYTHONPATH=src python -m pytest tests/contract/integrations tests/e2e/test_optuna_executable_cli.py -o addopts='' -q`

## CI 確認記録（読み取りのみ、2026-12-28 実測）

`git fetch origin` exit 0。`gh run list --workflow ci.yml --limit 5` 実測出力:

```text
completed	success	docs: record local executor PR integration	CI	feature/local-extended-harness-executors	pull_request	52091126503	39s	2026-12-27T09:55:01Z
completed	success	feat: complete local harness executors and review fixes	CI	feature/local-extended-harness-executors	pull_request	52090920634	41s	2026-12-27T09:53:07Z
completed	success	feat: integrate remaining implementation with verified platform	CI	impl/remaining-20261227	pull_request	52084225139	37s	2026-12-27T08:53:34Z
completed	success	feat: implement executable optimization platform	CI	feat/unified-platform-verified	pull_request	52081966966	42s	2026-12-27T08:32:41Z
completed	success	docs: define full OSS integration and operational completion gates	CI	docs/full-platform-acceptance	pull_request	52081197579	51s	2026-12-27T08:25:41Z
```

- 最新 run `52091126503`（`gh run view` 実測）: conclusion `success`、event
  `pull_request`、headBranch `feature/local-extended-harness-executors`、
  headSha `6a75561e937373cabd7bd7d3dc4d64cef953e9aa`、
  createdAt 2026-12-27T09:55:01Z / updatedAt 09:55:40Z。
- origin/main HEAD `adc3bc9` は PR #11 の merge commit（`gh pr view 11`: state MERGED、
  mergeCommit `adc3bc9`、mergedAt 2026-12-27T09:55:55Z）。
- **content 一致（実測）**: `git rev-parse 'adc3bc9^{tree}' '6a75561^{tree}'` →
  両者とも `6999613093f77ffbe9df38c316d09940cb083abd`。すなわち origin/main HEAD の
  ツリー内容は CI 成功 run が検証した PR head と同一 → required CI は main 内容に対し
  成功として確認できる。
- skip 監査: 既定（system Python）suite の skip 3 件は optional 依存の
  `pytest.importorskip`（`optuna==5.1.0` ×2: [optuna_contract offline](../../tests/contract/integrations/optuna_contract/test_optuna_offline.py)、
  [optuna executable CLI e2e](../../tests/e2e/test_optuna_executable_cli.py)；
  `opik==2.5.16` ×1: [opik_contract offline](../../tests/contract/integrations/opik_contract/test_opik_offline.py)）
  による意図的なもの。`oss-contract` job が extras を install し両路径を実行するため
  実 OSS job での意図しない skip はなし（ci.yml 引用と上記 skip 元の実測）。

## 再現手順（venv、Task 10 P01 と同一パターン）

```bash
# clean install（runtime + test のみ、optional 依存なし）
python3 -m venv /mnt/e/huggingface/tmp/opencode/clean-install-venv
/mnt/e/huggingface/tmp/opencode/clean-install-venv/bin/python -m pip install -e '.[dev]'
PYTHONPATH=src /mnt/e/huggingface/tmp/opencode/clean-install-venv/bin/python -m pytest tests -o addopts='' -q

# optional fixed-version 環境（oss-contract job と同条件、[VALIDATION.md](../implementation/VALIDATION.md) 引用）
python3 -m venv /mnt/e/huggingface/tmp/opencode/optuna-venv
/mnt/e/huggingface/tmp/opencode/optuna-venv/bin/python -m pip install 'optuna==5.1.0' 'opik==2.5.16'
PYTHONPATH=src /mnt/e/huggingface/tmp/opencode/optuna-venv/bin/python -m pytest tests -o addopts='' -q
```

設定検証: `PYTHONPATH=src python3 -m optimizer_platform.interfaces.cli.main --help` および
`... acceptance status`（exit 0、83 エントリ）。

## 環境 digest（2026-12-28 実測）

- system Python: `Python 3.14.4`（`python3 --version`）、pip `25.1.1`
- node: `v22.22.3`（opencode 系 skipif テストが skip されない理由）
- git: `2.53.0`、kernel: `Linux 7.3.8-resolute-local`（`uname -sr`）
- CI 側: ubuntu-latest + Python 3.12（ci.yml 引用）。system Python は requires-python
  `>=3.12` を充足。

## 既知制限

- live 未検証: live 証拠ゼロ（ledger A15 NOT_RUN、O/C/P 一部 NOT_RUN、I3/I4 live 0）。
  本 manifest は offline 検証のみ。
- branch `docs/full-completion` は未 push → CI 確認記録は origin/main（`adc3bc9`）時点の
  もの。本 worktree の変更（Task 2–14）は CI で未検証。
- ci.yml は `pull_request`/`workflow_dispatch` trigger のみ → main ブランチ自体の run は
  存在しない（workflow 設計上）。main 内容の CI 充足は上記 tree 一致で確認。
- 再現 venv 手順は Task 10 P01 証跡（`var/runs/full-completion-20261227/p01-clean-install.log`、
  Git 管理外）で実行済み。oss-contract job 相当の venv 実行は optuna-venv で実績あり
  （448 passed、[REMAINING_STATUS.md](../integrations/REMAINING_STATUS.md) 記録）。
