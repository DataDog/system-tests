#!/bin/bash
#
# Render a job's logs at the END of a GitLab CI after_script:
#   1. On failure only, dump the last N lines of every file under reports/ as
#      its own collapsible section. Nothing is dumped when the job succeeded
#      or was canceled (the full files are always available as artifacts).
#   2. On failure only, re-print the last N lines of the captured run.sh output
#      (when available).
#   3. Print a final banner explaining how to navigate the logs.
#
# Shared by the SSI / onboarding / k8s jobs so the logic lives in one place.
#
# Optional environment variables:
#   SCENARIO_SUFIX          Label shown in the section headers (defaults to "logs").
#   CI_PROJECT_DIR          GitLab built-in; used to locate run_output.log.
#   CI_JOB_STATUS           GitLab built-in (after_script): success | failed | canceled.
#                           Logs are dumped unless it is "success" or "canceled".
#   PRINT_LOGS_TAIL_LINES   Number of trailing lines dumped per file and from run_output.log (defaults to 200).
#   AWS_CONSOLE_URL         S3 console URL printed after the banner when set.

set -uo pipefail

# The collapsible-section helper lives next to this script.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
COLLAPSIBLE_LOGS_SCRIPT="${SCRIPT_DIR}/gitlab_collapsible_logs.sh"

LABEL="${SCENARIO_SUFIX:-logs}"
TAIL_LINES="${PRINT_LOGS_TAIL_LINES:-200}"
if ! [[ "${TAIL_LINES}" =~ ^[0-9]+$ ]]; then
  echo "Invalid PRINT_LOGS_TAIL_LINES='${TAIL_LINES}', using 200"
  TAIL_LINES=200
fi

# Logs are dumped only when the job failed.
case "${CI_JOB_STATUS:-}" in
  success | canceled)
    echo "Job status is '${CI_JOB_STATUS}': skipping log dump (files are available in the job artifacts)"
    DUMP_LOGS=false
    ;;
  *)
    DUMP_LOGS=true
    ;;
esac

# 1. Dump the tail of every log file as a collapsible section.
if [ "${DUMP_LOGS}" = true ]; then
  if [ -f "${COLLAPSIBLE_LOGS_SCRIPT}" ]; then
    while IFS= read -r -d '' file; do
      section_id=$(printf '%s' "$file" | tr -c '[:alnum:]' '_')
      bash "${COLLAPSIBLE_LOGS_SCRIPT}" "$file" "logs_${LABEL}_${section_id}" "Logs for ${LABEL} - ${file} (last ${TAIL_LINES} lines)" "${TAIL_LINES}"
    done < <(find reports -type f \! -name tests.log -print0)
  else
    echo "Skipping collapsible log dump: ${COLLAPSIBLE_LOGS_SCRIPT} not found"
  fi
fi

# 2. Re-print the end of the captured run.sh output, only on failure.
if [ "${DUMP_LOGS}" = true ] && [ -n "${CI_PROJECT_DIR:-}" ] && [ -f "${CI_PROJECT_DIR}/run_output.log" ]; then
  printf '\n%s\n  Test run summary (last %s lines, captured from script: step)\n%s\n\n' \
    "================================================================================" \
    "${TAIL_LINES}" \
    "================================================================================"
  tail -n "${TAIL_LINES}" "${CI_PROJECT_DIR}/run_output.log"
fi

# 3. Point at GitLab's full log. Collapsed sections only expand there.
printf '\nFor a better experience viewing these logs in GitLab, click "View full log".\n'
if [ -n "${AWS_CONSOLE_URL:-}" ]; then
  printf 'Logs on S3: %s\n' "${AWS_CONSOLE_URL}"
fi
printf '\n'
