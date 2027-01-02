# 開発検証ランナー（F04 / Issue #18）

`scripts/dev_verify.py` は、pytest・Ruff lint・mypy 型検査・成果物照合（docs リン/YAML）・uv.lock digest ドリフトを**独立サブプロセス**で実行し、検査ごとの終了値を機械可読 JSON（`--evidence`）へ保存するランナーです。いずれかの検査が fail なら全体終了コード 1 です。**skip は PASS 換算しません**: `--require-no-skip` 付きの job では skipped が 1 件でも pytest 検査が fail になります（importorskip による必須 SDK 欠落の隠蔽を防ぐ）。ツール欠落も skip ではなく fail として記録します。

型検査器は [TDD](TDD.md) 提案の mypy 案に固定しました。mypy 案と ty 案は同じ課題・同じスコープ（このリポジトリの `src` 全木と F01–F03 変更スコープ）で診断を比較し、証拠 `var/runs/acceptance-followup-20261228/f04-report.md` に残したうえで、診断数の多寡ではなく（a）既存 TDD 提案との整合、（b）サードパーティ（PyYAML/optuna/opik）の stub エコシステム、（c）成熟度・安定性から mypy を選びました。固定版: `ruff==0.17.8`、`mypy==2.5.0`（CI とローカル再現は pip install 方式の既存慣習に従います）。

## uv.lock 再現マニフェスト

uv.lock は F04 で変更しません（sha256、実行前後で一致を実測・記録）:

```text
uv.lock sha256: 704744b40453c01f3677b5dad2099f700483d52a11790075310814144cca134b
```

2027-01-02 更新: full-merge sync (main 2d68dde, PR #66/#67/#69 マージ後) の uv.lock は両者の git auto-merge union であり、main 側の dev/qa パッケージ（bandit, mypy, ruff, semgrep, pip-audit, pre-commit, pytest-cov/xdist/benchmark, cryptography, mcp ほか）を追加・削除ゼロ、click/rich/typer は main のピンに解決。`uv lock --check` は exit 0。旧記録値 01bd092... は 83daafa の lock。tamper 検知 semantics は不変（記録値と実体の照合は継続）。

2027-01-01 更新: main 統合マージ (d13a6db) で uv.lock は `{ name = "pydantic" }` と `{ name = "pydantic", specifier = ">=2" }` の2行のみ追加（main の pyproject 由来）。旧記録値 626518e... は cb47c9e の lock であり、`uv lock --check --offline` は exit 0。tamper 検知 semantics は不変（記録値と実体の照合は継続）。

CI の dev-verify job はこの記録値と実体を照合し、ドリフトなら失敗します。dev_verify の lock 検査は実行前後の digest 一致も独立に検証します。

## クリーン環境再現手順（P01）

```bash
# 固定版ツール込みのクリーンインストール（Python 3.12 想定）
python3 -m venv .venv-f04 && . .venv-f04/bin/activate
python -m pip install --upgrade pip
python -m pip install -e '.[dev,optuna,opik]'
python -m pip install ruff==0.17.8 mypy==2.5.0 hypothesis==6.179.0

# 独立検査ランナー（pytest・lint・型・成果物・ロック、各自の終了値を JSON 保存）
python scripts/dev_verify.py --project-root . \
  --evidence var/runs/local/dev-verify.json --python python
cat var/runs/local/dev-verify.json

# 必須 SDK job（oss）の skip ゲート: 意図しない skip が 1 件でも失敗
python scripts/dev_verify.py --project-root . \
  --evidence var/runs/local/oss-contract.json --python python --only pytest \
  --pytest-targets tests/contract/integrations tests/e2e/test_optuna_executable_cli.py \
  --require-no-skip
```

CI 定義は [.github/workflows/ci.yml](../../.github/workflows/ci.yml) の `test` / `oss-contract` / `dev-verify` job です。詳細な受入条件は [FOLLOWUP_TDD.md](FOLLOWUP_TDD.md) F04 節、最終受入基準は [FINAL_ACCEPTANCE.md](FINAL_ACCEPTANCE.md)（P01/P05/P14）を参照してください。

## スコープの正直な限定（残違反は debt として記録）

- **lint**: `[tool.ruff.lint] select = E4,E7,E9,F`（クラシック既定）。ruff 0.17 の広い既定ルールセットでは src+tests に 218 件の既存指摘があり、本ゲートは E4/E7/E9,F の 21 件を全修正して green にしました。残り（広いルールセット分）は debt として f04-report.md に列挙しています。閾値は緩めていません。
- **型検査**: `[tool.mypy] files` は F01–F03 の変更モジュールのうち mypy クリーンな 7 ファイル＋`scripts/dev_verify.py`（計 8、エラー 0）。`src` 全木には 118 件の既存 mypy エラーがあり、内訳（experiment_runner.py 34、optuna_adapter.py 11、main.py 修正前 4 など）は f04-report.md に列挙しています。tests は型検査対象外です。
- **skip 増禁止**: 既存 job の skip 慣習（system suite の importorskip）は変えていません。必須 SDK job だけを `--require-no-skip` でゲートします。
- **F05 障害試験の依存 pin**: `tests/integration/test_accounting_faults.py` は Hypothesis を使います。固定版 `hypothesis==6.179.0` を CI の `test` / `dev-verify` job の pip install 步骤で導入します（ruff/mypy と同じ pin 慣習・uv.lock は変更しません）。`importorskip` は使わないため、依存欠落は collection error で顕在化し、skip に隠れません（skip≠PASS）。full suite の skip 数は F04 と同じ 5 件のままです（実測: 571 passed / 5 skipped）。
- **F06 最終集合比較参照の pin**: `scripts/verify_holdout_reference.py` は statsmodels（固定版 `statsmodels==0.15.0`、`python3 -m pip install --user --break-system-packages statsmodels==0.15.0`）を**独立した比較検証のみ**に使用します（Ruling B: PyPI 固定版 install は非ゲート）。業務コードは statsmodels を import せず、uv.lock は変更しません。スクリプトは pytest 対象外のため skip 数に影響しません（skip≠PASS）。
- **F07 リリース監査（依存license・脆弱性・送信範囲）**: `scripts/sbom_report.py` と `tests/integration/test_release_audit.py` は stdlib のみ（tomllib/hashlib/json、catalog 読込は既存 PyYAML）で**新規 pip pin なし**、uv.lock は変更しません（recorded digest `2fa7102…c77fb` との一致を試験で再証明）。live 脆弱性DB照合（pip-audit/OSV/GHSA 等）は **G7（network scan）ゲート対象→未許可のため NOT_RUN**；監査は repo 内合成 fixture DB（`tests/fixtures/release_audit_db.json`、entry は `SYNTH-` .prefix の模擬データ）と照合し、DB欠落・期限切れは PASS/FAIL ではなく UNDETERMINED として報告します（skip≠PASS、未判定を合格に換算しない）。