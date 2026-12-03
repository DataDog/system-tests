#!/bin/bash
#
# after_script entry point of the Docker SSI, AWS SSI and K8s lib injection GitLab jobs.
# All the logic lives in gitlab_finalize_job.py.
#
# Usage:
#   gitlab_finalize_job.sh --profile <docker|aws|k8s>

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SYSTEM_TESTS_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"

# The virtualenv is missing when the job fails before ./build.sh creates it.
PYTHON="${SYSTEM_TESTS_DIR}/venv/bin/python"
if [[ ! -x "${PYTHON}" ]]; then
  PYTHON="python3"
fi

# Wrap all the output in a collapsed GitLab section, so the after_script is folded by default.
printf '\033[0Ksection_start:%d:after_script_finalize[collapsed=true]\r\033[0Kafter_script: finalize job\n' "$(date +%s)"
status=0
"${PYTHON}" -u "${SCRIPT_DIR}/gitlab_finalize_job.py" "$@" || status=$?
printf '\033[0Ksection_end:%d:after_script_finalize\r\033[0K\n' "$(date +%s)"
exit "${status}"
