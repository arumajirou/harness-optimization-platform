#!/usr/bin/env bash
# adapters.sh list|check|downloads|choose [options]   See docs/operations/ADAPTERS.md
set -Eeuo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
umask 077
export PYTHONPATH="$root/src${PYTHONPATH:+:$PYTHONPATH}"
exec "${PYTHON:-python3}" -m optimizer_platform.integrations.adapters \
  --catalog "${ADAPTER_CATALOG:-$root/configs/experiments/adapters/catalog.toml}" "$@"
