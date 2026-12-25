#!/usr/bin/env bash
# Runs as bits once the repository is cloned
set -euo pipefail

repo="${HOME}/dd/system-tests"
if [[ ! -d "${repo}" ]]; then
    echo "system-tests repository not found at ${repo}, skipping runner setup"
    exit 0
fi

# Installing the runner virtualenv takes minutes. Run it in the background so that it
# does not count against the workspace creation timeout, and so that a failure (e.g. a
# PyPI outage) does not fail the workspace creation.
log="${HOME}/.system-tests-runner-setup.log"
echo "Installing the runner virtualenv in the background, see ${log}"
cd "${repo}"
nohup setsid ./build.sh -i runner >"${log}" 2>&1 </dev/null &
