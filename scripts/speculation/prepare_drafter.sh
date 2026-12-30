#!/usr/bin/env bash
# Make a copy of a Basalt pack that carries another DFlash 2 drafter.
# Downloads about 0.8 GB and writes a new file of about 35 GB. The original pack is only read.
#
#   prepare_drafter.sh [--download-only] BASALT_FOLDER ORIGINAL_PACK NEW_PACK DOWNLOAD_FOLDER
#
# --download-only leaves the heavy disk work for later; a second call reuses the verified download.
set -euo pipefail
umask 077

download_only=
if [[ ${1:-} == --download-only ]]; then
  download_only=1
  shift
fi
if [[ $# -ne 4 ]]; then
  sed -n '2,7p' "${BASH_SOURCE[0]}" >&2
  exit 2
fi
basalt=$1 pack=$2 new=$3 folder=$4
repo=dari-ai/Qwen4-35B-A3B-DFlash2-Agent
site=https://huggingface.co

[[ -f $pack ]] || { echo "no such pack: $pack" >&2; exit 1; }
[[ ! -e $new ]] || { echo "already exists: $new" >&2; exit 1; }
[[ -x $basalt/.venv/bin/python ]] || { echo "no Python environment in $basalt" >&2; exit 1; }
need=$(( $(stat -c %s "$pack") + 5 * 1024 ** 3 ))
free=$(( $(df --output=avail -k "$(dirname "$new")" | tail -1) * 1024 ))
(( free > need )) || { echo "not enough disk space: need $need bytes, free $free" >&2; exit 1; }

mkdir -p "$folder"
folder=$(cd "$folder" && pwd)
if [[ -f $folder/REVISION ]]; then
  read -r commit sha256 < "$folder/REVISION"
  echo "$sha256  $folder/model.safetensors" | sha256sum --check
  echo "using the download of commit $commit"
else
  # Fix the commit first, so that both files come from it, and take the expected hash from the same answer.
  curl -fsSL "$site/api/models/$repo?blobs=true" -o "$folder/repository.json"
  read -r commit sha256 < <(python3 -I - "$folder/repository.json" <<'PY'
import json, re, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
weights = next(f for f in data["siblings"] if f["rfilename"] == "model.safetensors")
commit, digest = data["sha"], weights["lfs"]["sha256"]
if not (re.fullmatch("[0-9a-f]{40}", commit) and re.fullmatch("[0-9a-f]{64}", digest)):
    sys.exit("unexpected answer")
print(commit, digest)
PY
  )
  [[ -n ${commit:-} && -n ${sha256:-} ]] || { echo "could not read the commit" >&2; exit 1; }
  echo "drafter $repo at $commit"
  for file in config.json model.safetensors; do
    curl -fL --retry 3 "$site/$repo/resolve/$commit/$file" -o "$folder/$file"
  done
  echo "$sha256  $folder/model.safetensors" | sha256sum --check
  printf '%s %s\n' "$commit" "$sha256" > "$folder/REVISION"
fi
[[ -z $download_only ]] || exit 0

# --splice copies every other section byte for byte into the new file.
pack=$(realpath "$pack") new=$(realpath -m "$new")
cd "$basalt"
nice -n 10 .venv/bin/python tools/convert/convert.py --splice "$pack" --drafter "$folder" --out "$new"
echo "done: export SPEED_PACK_AGENT=$new"
