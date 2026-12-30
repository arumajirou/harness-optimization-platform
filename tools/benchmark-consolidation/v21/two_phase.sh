#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
HERE="$(cd -- "$(dirname -- "$0")" && pwd)"
BASE="$HOME/.local/state/benchmark-direct/20261230-201015-3352669"
export WORK="$(cat "$BASE/WORKTREE")" EXPECTED=f2540cc4627d42c65e73c85be7f09b076642cf82
export RUNTIME=/mnt/e/env/harness/benchmark-runtime API=http://127.0.0.1:19290 MODEL=swift-qwen4-35b-a3b-lora-opt-20261230194527-3039644-512k
export IMAGE=sha256:26b118098bef281fe8dfe999bf05f1d5b45374b4e6c00161ec0f30592aef4740
export SUCCESS="$HOME/.local/state/benchmark-evalplus-subset/20261230-202730-3588248"
export OUT="$HOME/.local/state/benchmark-two-phase/v2"
export OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 RAYON_NUM_THREADS=1 CUDA_VISIBLE_DEVICES='' HIP_VISIBLE_DEVICES='' HF_HUB_OFFLINE=1 HF_DATASETS_OFFLINE=1 TRANSFORMERS_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1
mkdir -p "$OUT" "$HOME/.local/state/benchmark-serial-api"
exec 9>"$HOME/.local/state/benchmark-serial-api/client.lock"
flock -n 9 || exit 3
exec > >(tee -a "$OUT/run.log") 2>&1
trap 'rc=$?; echo "$rc" > "$OUT/EXIT_CODE"; echo "EXIT_CODE=$rc EVIDENCE=$OUT"' EXIT
if [[ -f "$OUT/SHA256SUMS" ]]; then (cd "$OUT" && sha256sum -c SHA256SUMS >/dev/null); fi
OLD=/mnt/e/env/tools/benchmark-two-phase-v2
(cd "$OLD" && sha256sum -c "$HERE/V2.original.sha256")
AUDIT="$HOME/.local/state/benchmark-context-audit/20261230-205959"
(cd "$AUDIT" && sha256sum -c SHA256SUMS >/dev/null)
if [[ ! -f "$OUT/v21-original.sha256" ]]; then cp "$OUT/SHA256SUMS" "$OUT/v21-original.sha256"; fi
test "$(git -C "$WORK" rev-parse HEAD)" = "$EXPECTED"
test -z "$(git -C "$WORK" status --porcelain --untracked-files=no)"
(cd "$HERE" && sha256sum -c two_phase.package.sha256)
command -v gitleaks >/dev/null || { echo "実Scanner gitleaks 不在"; exit 3; }
gitleaks detect --no-git --source "$HERE" --redact --report-path "$OUT/scanner.json"
cd "$WORK"
rc=0
timeout --signal=TERM --kill-after=10s 7200 "$BASE/venv/bin/python" -u "$HERE/two_phase.py" || rc=$?
(cd "$OUT" && find . -type f ! -name SHA256SUMS ! -name run.log ! -name EXIT_CODE -print0 | sort -z | xargs -0 -r sha256sum > SHA256SUMS && sha256sum -c SHA256SUMS >/dev/null)
exit "$rc"
