#!/usr/bin/env bash
# UDEO v2.0 COMMAND PERFORMANCE CAMPAIGN — runs AFTER test campaign (no concurrent benchmarks)
set -u
WT=/mnt/e/env/harness/worktrees/hop-main-baseline-20270102
EV=/home/az/hop-audit/performance/udeo-v2-20270102
cd "$WT" || exit 9
OUT=$EV/command_campaign.csv
echo "command,mean_s,min_s,max_s,median_s,runs" > "$OUT"

hf() {
  local name="$1"; shift
  local res
  res=$(hyperfine --warmup 2 --runs 5 --export-json /tmp/hf.json -- "$@" 2>/dev/null)
  python3 - "$OUT" "$name" /tmp/hf.json <<'EOF'
import json,sys
out,name,path=sys.argv[1],sys.argv[2],sys.argv[3]
d=json.load(open(path))['results'][0]
times=sorted(d['times'])
med=times[len(times)//2] if len(times)%2 else (times[len(times)//2-1]+times[len(times)//2])/2
with open(out,'a') as f:
    f.write(f"{name},{d['mean']:.4f},{d['min']:.4f},{d['max']:.4f},{med:.4f},{d['runs']}\n")
EOF
}

hf "git_status" git status --porcelain
hf "git_rev_parse" git rev-parse HEAD
hf "uv_ruff_version" uv run --extra dev ruff --version
hf "python_import_optimizer" env PYTHONPATH=src .venv/bin/python -c "import optimizer_platform"
hf "pytest_collect_only" env PYTHONPATH=src .venv/bin/python -m pytest tests -o addopts='' --collect-only -q -p no:cacheprovider
hf "ripgrep_search" grep -rn "def main" src/optimizer_platform --include='*.py'
hf "headroom_version" headroom --version
hf "make_run_id" make run-id
hf "sha256_deliverables" sha256sum /mnt/e/env/harness/worktrees/hop-udeo-v2-20270102/deliverables/udeo-v1/SHA256SUMS
echo COMMAND_CAMPAIGN_DONE