#!/usr/bin/env bash
# Build scripts/thinking/residuals.cpp against a fixed llama.cpp, for the CPU only:
#   scripts/thinking/residuals.sh FOLDER        writes FOLDER/residuals
# Needs git, cmake and a C++17 compiler. JOBS (4) limits the compiler processes.
set -Eeuo pipefail
umask 077
commit=4ce0974e706b419540b3b3e94d08210963761654
here="$(cd "$(dirname "$0")" && pwd)"
[ $# -eq 1 ] || { echo "usage: $0 FOLDER" >&2; exit 2; }
mkdir -p "$1"
cd "$1"
if [ ! -d llama.cpp ]; then
  git init -q llama.cpp
  git -C llama.cpp fetch -q --depth 1 https://github.com/ggml-org/llama.cpp "$commit"
  git -C llama.cpp checkout -q --detach FETCH_HEAD
fi
[ "$(git -C llama.cpp rev-parse HEAD)" = "$commit" ] || { echo "llama.cpp is not at $commit" >&2; exit 1; }
cmake -S llama.cpp -B build -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF \
  -DLLAMA_BUILD_COMMON=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_TOOLS=OFF \
  -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_SERVER=OFF -DLLAMA_BUILD_APP=OFF >/dev/null
cmake --build build --target llama -j "${JOBS:-4}" >/dev/null
libs=(build/src/libllama.a)
for name in ggml ggml-cpu ggml-base; do libs+=("build/ggml/src/lib$name.a"); done
"${CXX:-c++}" -O2 -std=c++17 -I llama.cpp/include -I llama.cpp/ggml/include "$here/residuals.cpp" \
  -o residuals "${libs[@]}" -fopenmp -lpthread -ldl
echo "$PWD/residuals"
