#!/usr/bin/env bash
# compare.sh check|run|report|export [options]   See docs/operations/QWEN4_SPEED.md
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
umask 077
export PYTHONPATH="$root/src${PYTHONPATH:+:$PYTHONPATH}"
exec "${PYTHON:-python3}" -m optimizer_platform.integrations.speculation \
  --config "${SPEED_CONFIG:-$root/configs/experiments/speculation/basalt.toml}" "$@"
