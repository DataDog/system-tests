#!/usr/bin/env bash
# Runs as bits once the repository is cloned
set -euo pipefail

repo="${HOME}/dd/system-tests"
if [[ ! -d "${repo}" ]]; then
    echo "system-tests repository not found at ${repo}, skipping runner setup"
    exit 0
fi

cd "${repo}"
# A failure (e.g. PyPI outage) must not fail the workspace creation
if ! ./build.sh -i runner; then
    echo "Runner setup failed, run ./build.sh -i runner in ${repo}" >&2
fi
