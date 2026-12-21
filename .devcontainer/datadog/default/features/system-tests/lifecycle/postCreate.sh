#!/usr/bin/env bash
# Runs as bits once the repository is cloned
set -euo pipefail

repo="${HOME}/dd/system-tests"
if [[ ! -d "${repo}" ]]; then
    echo "system-tests repository not found at ${repo}, skipping runner setup"
    exit 0
fi

cd "${repo}"
./build.sh -i runner
