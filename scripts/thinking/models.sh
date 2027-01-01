#!/usr/bin/env bash
# models.sh check|run|report|export [options]   Compare two models. See docs/operations/QWEN4_MODELS.md
set -Eeuo pipefail
umask 077
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
export PYTHONPATH="$root/src${PYTHONPATH:+:$PYTHONPATH}"
exec "${PYTHON:-python3}" -m optimizer_platform.integrations.thinking.models \
  --config "${SPEED_CONFIG:-$root/configs/experiments/speculation/models.toml}" "$@"
