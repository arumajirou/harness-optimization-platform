#!/usr/bin/env bash
# UDEO v3.1 §1 automatic handoff: v2 campaign completion -> evidence
# validation (PID identity + start field + raw-log evidence, NOT PID alone)
# -> checkpoint file -> v3 preflight -> v3 runner. No LLM in the chain.
set -u
PID=${1:?v2 campaign PID}; ST=${2:?v2 /proc/PID/stat field 22}
EV=/home/az/hop-audit/performance/udeo-v2-20270102
VT=/mnt/e/env/harness/worktrees/hop-udeo-v3-20270102
HW=$EV/handoff
mkdir -p "$HW"

# phase 1: wait for exit while the PID identity matches
while kill -0 "$PID" 2>/dev/null; do
  st=$(awk '{print $22}' "/proc/$PID/stat" 2>/dev/null || echo GONE)
  if [ "$st" != "$ST" ]; then
    printf '{"status":"HANDOFF_ABORT","reason":"pid identity mismatch","pid":%s,"seen":"%s"}\n' "$PID" "$st" > "$HW/HANDOFF_EVIDENCE.json"
    exit 3
  fi
  sleep 5
done

# phase 2: evidence validation (exit records, completeness, hashes)
fail=0
grep -q CAMPAIGN_DONE "$EV/campaign_stdout.log" 2>/dev/null || fail=1
grep -q 'campaign end' "$EV/campaign_raw.txt" 2>/dev/null || fail=1
nw=$(grep -a 'WALL=' "$EV/campaign_raw.txt" | wc -l)
[ "$nw" -ge 35 ] || fail=1
# per-arm final value rule (v3.1 §3): the LAST WALL line of every expected
# arm must be EXIT=0; superseded failed runs stay on record, not deleted.
for arm in collect serial xdist_n2 xdist_n4 xdist_n6 xdist_n8 dist_load \
           dist_loadscope dist_loadfile dist_worksteal testmon_cold \
           testmon_warm testmon_changed coverage; do
  last=$(grep -a "^$arm|" "$EV/campaign_raw.txt" | grep -a 'WALL=' | tail -1)
  [ -n "$last" ] || { fail=1; echo "missing arm $arm" >> "$HW/refusals.txt"; }
  case "$last" in *EXIT=0*) ;; *) fail=1; echo "arm $arm last line not EXIT=0" >> "$HW/refusals.txt";; esac
done
grep -a 'shell_rc=' "$EV/campaign_raw.txt" | grep -vq 'shell_rc=0' && fail=1
grep -aq '^preflight_f4|rc=0' "$EV/campaign_raw.txt" || fail=1
sha_raw=$(sha256sum "$EV/campaign_raw.txt" | cut -d' ' -f1)
sha_out=$(sha256sum "$EV/campaign_stdout.log" | cut -d' ' -f1)
if [ "$fail" -ne 0 ]; then
  printf '{"status":"HANDOFF_REFUSED","reason":"evidence invalid","pid":%s,"wall_lines":%s,"sha_raw":"%s"}\n' "$PID" "$nw" "$sha_raw" > "$HW/HANDOFF_EVIDENCE.json"
  exit 4
fi
printf '{"status":"V2_VERIFIED","pid":%s,"pid_start_field":"%s","wall_lines":%s,"sha_raw":"%s","sha_stdout":"%s","ts":"%s"}\n' \
  "$PID" "$ST" "$nw" "$sha_raw" "$sha_out" "$(date -Is)" > "$HW/HANDOFF_EVIDENCE.json"

# phase 3: v3 preflight, then the v3 runner (single launch, no LLM)
cd "$VT" || exit 5
python3 scripts/udeo_campaign.py preflight > "$HW/v3_preflight.json" 2>&1 || {
  printf '{"status":"PREFLIGHT_FAILED"}\n' > "$HW/HANDOFF_EVIDENCE.json"; exit 6; }
exec python3 scripts/udeo_campaign.py run --state var/udeo-v3 >> "$HW/v3_run.log" 2>&1