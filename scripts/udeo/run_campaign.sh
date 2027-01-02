#!/usr/bin/env bash
# UDEO v2.0 TEST PERFORMANCE CAMPAIGN — serial execution, no concurrent benchmarks
set -u
WT=/mnt/e/env/harness/worktrees/hop-main-baseline-20270102
EV=/home/az/hop-audit/performance/udeo-v2-20270102
PY=$WT/.venv/bin/python
cd "$WT" || exit 9
SUMMARY=$EV/campaign_raw.txt
: > "$SUMMARY"
echo "campaign start $(date -Is)" >> "$SUMMARY"
uptime >> "$SUMMARY"
# preflight: F4 supervisor tests must pass with absolute PYTHONPATH (subprocess probe import)
env PYTHONPATH=/mnt/e/env/harness/worktrees/hop-main-baseline-20270102/src "$PY" -m pytest tests/unit/modules/test_phase4_f4.py -q -p no:cacheprovider > "$EV/preflight_f4.log" 2>&1
echo "preflight_f4|rc=$?|$(tail -1 "$EV/preflight_f4.log")" >> "$SUMMARY"

bench() {
  local name="$1"; shift
  local i log rc
  for i in 1 2 3; do
    log=$EV/${name}_run${i}.log
    /usr/bin/time -f "WALL=%e USER=%U SYS=%S MAXRSS_KB=%M EXIT=%x" \
      env PYTHONPATH=/mnt/e/env/harness/worktrees/hop-main-baseline-20270102/src "$PY" -m pytest tests -o addopts='' -q -p no:cacheprovider "$@" > "$log" 2>&1
    rc=$?
    echo "${name}|run${i}|$(grep -E 'passed|failed|error' "$log" | tail -1)|$(tail -1 "$log")|shell_rc=${rc}" >> "$SUMMARY"
  done
}

# collect-only timing (3x)
for i in 1 2 3; do
  /usr/bin/time -f "WALL=%e EXIT=%x" env PYTHONPATH=/mnt/e/env/harness/worktrees/hop-main-baseline-20270102/src "$PY" -m pytest tests -o addopts='' --collect-only -q -p no:cacheprovider > "$EV/collect_run${i}.log" 2>&1
  echo "collect|run${i}|$(grep -E 'collected' "$EV/collect_run${i}.log" | tail -1)|$(tail -1 "$EV/collect_run${i}.log")" >> "$SUMMARY"
done

bench serial
bench xdist_n2 -n 2
bench xdist_n4 -n 4
bench xdist_n6 -n 6
bench xdist_n8 -n 8
bench dist_load -n 4 --dist load
bench dist_loadscope -n 4 --dist loadscope
bench dist_loadfile -n 4 --dist loadfile
bench dist_worksteal -n 4 --dist worksteal

# testmon: cold / warm / changed-path (overlay env, same lock deps + testmon)
rm -f .testmondata
for i in 1; do
  /usr/bin/time -f "WALL=%e USER=%U SYS=%S MAXRSS_KB=%M EXIT=%x" \
    env PYTHONPATH=/mnt/e/env/harness/worktrees/hop-main-baseline-20270102/src uv run --with pytest-testmon==2.4.2 python -m pytest tests -o addopts='' -q -p no:cacheprovider > "$EV/testmon_cold_run1.log" 2>&1
  echo "testmon_cold|run1|$(grep -E 'passed|failed|error|selected' "$EV/testmon_cold_run1.log" | tail -1)|$(tail -1 "$EV/testmon_cold_run1.log")" >> "$SUMMARY"
done
for i in 1 2; do
  /usr/bin/time -f "WALL=%e USER=%U SYS=%S MAXRSS_KB=%M EXIT=%x" \
    env PYTHONPATH=/mnt/e/env/harness/worktrees/hop-main-baseline-20270102/src uv run --with pytest-testmon==2.4.2 python -m pytest tests -o addopts='' -q -p no:cacheprovider > "$EV/testmon_warm_run${i}.log" 2>&1
  echo "testmon_warm|run${i}|$(grep -E 'passed|failed|error|selected' "$EV/testmon_warm_run${i}.log" | tail -1)|$(tail -1 "$EV/testmon_warm_run${i}.log")" >> "$SUMMARY"
done
touch src/optimizer_platform/__init__.py 2>/dev/null || true
/usr/bin/time -f "WALL=%e USER=%U SYS=%S MAXRSS_KB=%M EXIT=%x" \
  env PYTHONPATH=/mnt/e/env/harness/worktrees/hop-main-baseline-20270102/src uv run --with pytest-testmon==2.4.2 python -m pytest tests -o addopts='' -q -p no:cacheprovider > "$EV/testmon_changed_run1.log" 2>&1
echo "testmon_changed|run1|$(grep -E 'passed|failed|error|selected' "$EV/testmon_changed_run1.log" | tail -1)|$(tail -1 "$EV/testmon_changed_run1.log")" >> "$SUMMARY"

# rustest probe (pytest-compatible fast runner candidate) — timeboxed
timeout 180 uv run --with rustest==1.1.5 rustest --help > "$EV/rustest_probe.log" 2>&1
echo "rustest_help|rc=$?|$(tail -1 "$EV/rustest_probe.log")" >> "$SUMMARY"

# coverage single run (serial)
/usr/bin/time -f "WALL=%e USER=%U SYS=%S MAXRSS_KB=%M EXIT=%x" \
  env PYTHONPATH=/mnt/e/env/harness/worktrees/hop-main-baseline-20270102/src "$PY" -m pytest tests -o addopts='' -q -p no:cacheprovider --cov=src/optimizer_platform --cov-report=term > "$EV/coverage_run1.log" 2>&1
echo "coverage|run1|$(grep -E 'passed|failed|TOTAL' "$EV/coverage_run1.log" | tail -1)|$(tail -1 "$EV/coverage_run1.log")" >> "$SUMMARY"

# marker inventory (semantics presence check)
for m in 'parametrize' 'async def' 'subprocess' 'monkeypatch' 'Mock\|mock'; do
  echo "marker|$m|$(grep -rE "$m" tests --include='*.py' -l | wc -l)" >> "$SUMMARY"
done
echo "campaign end $(date -Is)" >> "$SUMMARY"
uptime >> "$SUMMARY"
echo CAMPAIGN_DONE