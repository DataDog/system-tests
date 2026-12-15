#!/bin/bash
#
# Print a log file inside a GitLab CI collapsible section.
#
# Only the last <tail_lines> lines (default: 200) are emitted, with a note when
# the file was truncated. The file is never dumped in full.
# GitLab's web UI only parses the last ~500 KiB of the trace, so for big jobs
# some sections will appear uncollapsed in the live view; the user can use
# "Show complete raw" to see every section folded correctly, or download the
# artifact from `reports/` for the original file.
#
# Usage:
#   ./gitlab_collapsible_logs.sh <log_file> <section_name> <section_header> [tail_lines]
#
# Reference: https://docs.gitlab.com/ci/jobs/job_logs/#custom-collapsible-sections

set -euo pipefail

if [[ $# -lt 3 ]]; then
  echo "Usage: $0 <log_file> <section_name> <section_header> [tail_lines]" >&2
  exit 1
fi

LOG_FILE="$1"
SECTION_NAME="$2"
SECTION_HEADER="$3"
TAIL_LINES="${4:-200}"

if ! [[ "${TAIL_LINES}" =~ ^[0-9]+$ ]]; then
  echo "Invalid <tail_lines>: ${TAIL_LINES} (expected a non-negative integer)" >&2
  exit 1
fi

ts=$(date +%s)

printf '\033[0Ksection_start:%d:%s[collapsed=true]\r\033[0K%s\n' \
  "${ts}" "${SECTION_NAME}" "${SECTION_HEADER}"

if [[ -f "${LOG_FILE}" ]]; then
  total_lines=$(wc -l < "${LOG_FILE}" | tr -d ' ')
  if [[ "${total_lines}" -gt "${TAIL_LINES}" ]]; then
    echo "[... showing last ${TAIL_LINES} of ${total_lines} lines; full file in the job artifacts: ${LOG_FILE} ...]"
  fi
  tail -n "${TAIL_LINES}" "${LOG_FILE}"
  #Ensure GitLab section markers start on a new line, without
  #adding extra blank lines.
  if [[ -s "${LOG_FILE}" ]] && [[ -n "$(tail -c1 "${LOG_FILE}")" ]]; then
    printf '\n'
  fi
else
  echo "Log file not found: ${LOG_FILE}"
fi

printf '\033[0Ksection_end:%d:%s\r\033[0K\n' "${ts}" "${SECTION_NAME}"
