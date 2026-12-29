#!/usr/bin/env bash
# 経験記憶のコマンド。標準ライブラリだけで動く。例: experience.sh stats
# 保存先を変える場合: EXPERIENCE_DB=/path/to/experience.sqlite3
set -euo pipefail
root=$(cd "$(dirname "$(readlink -f "$0")")/../.." && pwd)
PYTHONPATH="$root/src" exec python3 -m optimizer_platform.integrations.experience_memory.memory \
  ${EXPERIENCE_DB:+--db "$EXPERIENCE_DB"} "$@"
