#!/usr/bin/env bash
# `crane` wrapper for the mirror_images CI job (see .gitlab-ci.yml), installed on PATH in
# front of the real binary.
#
# dd-repo-tools mirror_images.py runs `crane copy` once per image, without retrying. Docker
# Hub intermittently rejects some of the pulls (`DENIED: Request blocked` from
# auth.docker.io) while others of the same run succeed, so `crane copy` is retried here,
# with exponential backoff and jitter. A copy is idempotent. Retrying inside the single
# `mirror --sign` run, rather than re-running it, keeps every copied image in the set that
# this run signs: a failed run signs nothing, and a re-run skips the images it copied.
#
# Other subcommands are passed through as is: mirror_images.py relies on a failing
# `crane digest` to find the images missing from the mirror.
#
# Settings (environment):
#   CRANE_BIN                 real crane binary (default: /opt/crane/crane)
#   CRANE_COPY_MAX_ATTEMPTS   attempts per copy, the first one included (default: 6)
#   CRANE_COPY_INITIAL_DELAY  seconds before the first retry, doubled for each next one (default: 10)
#   CRANE_COPY_RETRY_LOG      file to append failed attempts to: mirror_images.py only shows
#                             crane's output when the copy fails for good (default: none)

set -uo pipefail

crane_bin="${CRANE_BIN:-/opt/crane/crane}"

if [[ "${1:-}" != "copy" ]]; then
  exec "$crane_bin" "$@"
fi

max_attempts="${CRANE_COPY_MAX_ATTEMPTS:-6}"
delay="${CRANE_COPY_INITIAL_DELAY:-10}"
retry_log="${CRANE_COPY_RETRY_LOG:-/dev/null}"

stderr_file="$(mktemp)"
trap 'rm -f "$stderr_file"' EXIT

for ((attempt = 1; ; attempt++)); do
  "$crane_bin" "$@" 2>"$stderr_file" && exit 0
  status=$?
  error="$(tail -n 1 "$stderr_file")"

  if ((attempt >= max_attempts)); then
    echo "crane $* failed ${attempt} times, giving up: ${error}" >>"$retry_log"
    cat "$stderr_file" >&2
    exit "$status"
  fi

  # Jitter spreads the retries of the copies that failed together.
  wait_s=$((delay + RANDOM % (delay / 2 + 1)))
  echo "crane $* failed (attempt ${attempt}/${max_attempts}), retrying in ${wait_s}s: ${error}" >>"$retry_log"
  sleep "$wait_s"
  delay=$((delay * 2))
done
