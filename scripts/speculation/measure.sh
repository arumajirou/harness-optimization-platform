#!/usr/bin/env bash
# Stop the everyday LLM server, compare, and always bring the server back.
#
#   measure.sh start OUT_FOLDER     run in the background as a systemd user unit
#   measure.sh restore              bring the everyday server back by hand
#
# Needs SPEED_SERVICE (the user unit to stop) and SPEED_LOAD_URL (a GET that loads the everyday model),
# besides the variables of configs/experiments/speculation/basalt.toml.
# systemd runs "restore" after the comparison ends for any reason (error, kill, time limit), and before
# that it ends every process of the comparison, so that the GPU is free again.
set -euo pipefail
umask 077
self="$(realpath "${BASH_SOURCE[0]}")"
here="$(dirname "$self")"
unit=qwen4-speed
total_minutes=${SPEED_MINUTES:-75}   # measuring; the unit itself is ended 8 minutes later
: "${SPEED_SERVICE:?}" "${SPEED_LOAD_URL:?}"

case "${1:-}" in
  start)
    out="$(realpath -m "${2:?OUT_FOLDER}")"
    mkdir -p "$out"
    pass=()
    for name in PATH PYTHON SPEED_SERVICE SPEED_LOAD_URL SPEED_CONFIG SPEED_MINUTES SPEED_BASALT SPEED_PACK \
      SPEED_PACK_AGENT SPEED_BASALT_NEW SPEED_NO_GPU_CHECK; do
      [[ -z ${!name:-} ]] || pass+=("--setenv=$name=${!name}")
    done
    systemd-run --user --unit="$unit" --collect "${pass[@]}" \
      --property=RuntimeMaxSec=$(((total_minutes + 8) * 60)) \
      --property=TimeoutStopSec=420 \
      --property="StandardOutput=append:$out/measure.log" --property="StandardError=append:$out/measure.log" \
      --property="ExecStopPost=$self restore" \
      "$self" inside "$out"
    ;;
  inside)
    out=$2
    began=$SECONDS
    echo "$(date '+%F %T') stopping $SPEED_SERVICE"
    systemctl --user stop "$SPEED_SERVICE"
    run() { "$here/compare.sh" run --out "$out" ${SPEED_NO_GPU_CHECK:+--no-gpu-check} "$@"; }
    run --rounds 1 --minutes "$total_minutes"
    used=$(((SECONDS - began) / 60 + 1))
    left=$((total_minutes - used))
    # The second round runs backwards and ends with the baseline, so it only helps when it fits as a whole.
    if ((left >= used)); then
      run --rounds 2 --minutes "$left"
    elif ((left * 2 >= used)); then
      echo "not enough time for all; second round for the main candidates only"
      run --rounds 2 --minutes "$left" --variants "${SPEED_SECOND:-today,draft-agent,engine-new,engine-agent}"
    else
      echo "no time for a second round"
    fi
    ;;
  restore)
    echo "$(date '+%F %T') starting $SPEED_SERVICE"
    systemctl --user start "$SPEED_SERVICE"
    for _ in $(seq 60); do
      if curl -fsS --noproxy '*' --max-time 300 "$SPEED_LOAD_URL"; then
        echo; echo "$(date '+%F %T') everyday model is loaded"
        exit 0
      fi
      sleep 5
    done
    echo "$(date '+%F %T') the everyday model did NOT load" >&2
    exit 1
    ;;
  *)
    sed -n '2,11p' "$self" >&2
    exit 2
    ;;
esac
