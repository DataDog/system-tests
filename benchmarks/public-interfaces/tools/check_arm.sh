#!/usr/bin/env bash
# Build a throwaway arm tree from HEAD and run the mechanical checks on it (lint-imports, mypy).
# Not the benchmark harness: a check that the overlay is consistent.
#
# Usage: [UPDATE_OVERLAY=1] tools/check_arm.sh {a,b} [python venv bin dir]
# UPDATE_OVERLAY=1 rewrites overlay/.importlinter from the generator instead of checking it.
set -euo pipefail

arm=$1
bin=${2:-}
here=$(cd "$(dirname "$0")/.." && pwd)
repo=$(git -C "$here" rev-parse --show-toplevel)
tree=$(mktemp -d)/arm_$arm

mkdir -p "$tree"
git -C "$repo" archive HEAD | tar -x -C "$tree"
rm -rf "$tree/benchmarks" "$tree/docs/RFCs/public-interfaces.md"
find "$tree/tests" -name 'test_*.py' -delete

if [[ $arm == b ]]; then
    cp -R "$here/overlay/." "$tree/"
    # the overlay's .importlinter must be what the generator gives on this tree
    git -C "$repo" show HEAD:.importlinter > "$tree/.importlinter"
fi
"${bin:+$bin/}python" "$here/tools/importlinter_for_arm.py" "$arm" "$tree" > "$tree/.importlinter.generated"
if [[ $arm == b ]]; then
    if [[ ${UPDATE_OVERLAY:-} == 1 ]]; then
        cp "$tree/.importlinter.generated" "$here/overlay/.importlinter"
    fi
    diff -u "$here/overlay/.importlinter" "$tree/.importlinter.generated"
fi
mv "$tree/.importlinter.generated" "$tree/.importlinter"

cd "$tree"
echo "== $tree"
"${bin:+$bin/}lint-imports"
"${bin:+$bin/}mypy" --no-incremental
