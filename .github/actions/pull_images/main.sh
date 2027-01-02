#!/usr/bin/env bash
# Logs in to Docker Hub (if credentials are provided) and pulls the images
# listed in compose.yaml, retrying on failure.
#
# A failed command is retried with backoff unless its output matches one of
# NON_RETRYABLE_PATTERNS. Registry auth errors on the pull ("unauthorized",
# "authentication required", "denied", ...) are retried: Docker Hub and ghcr.io
# return them transiently, even right after a successful login. When the pull
# fails with an auth error and Docker Hub credentials are set, the login is
# re-run before the next attempt.
#
# Cloudflare bot or WAF challenge HTML pages (e.g. "Just a moment...") are
# capped at CLOUDFLARE_MAX_ATTEMPTS consecutive attempts and do not trigger a
# Docker Hub re-login: a one-off challenge can clear on a quick retry, but
# consecutive challenges indicate an IP-level block on the runner that the
# Docker client cannot solve.
#
# Expects DOCKERHUB_USERNAME / DOCKERHUB_TOKEN in the environment (may be empty).

set -euo pipefail

# Backoff delay (seconds) indexed by attempt number (1-based)
# since github action
BACKOFF_SECONDS=(10 20 40 80 160 320 320 320 320 320 320 320 320 320 320 320)
MAX_ATTEMPTS="${#BACKOFF_SECONDS[@]}"

# Error patterns that should never be retried, because a retry can't fix them.
NON_RETRYABLE_PATTERNS=(
  # Docker Hub's answer to `docker login` with a wrong username/token. Kept
  # non-retryable: unlike the generic "unauthorized" seen on pulls, this message
  # is specific to rejected credentials, and retrying would only burn ~1h of
  # backoff before failing anyway. A wrong secret has to be fixed by a human.
  "incorrect username or password"
  # Configuration errors (missing docker compose plugin, bad compose.yaml)
  "unknown command: docker compose"
  "no configuration file provided: not found"
  "empty compose file"
  "yaml: construct errors"
)

# Error patterns (extended regex, case-insensitive) identifying a Cloudflare
# bot or WAF challenge HTML page returned by a registry (e.g. Docker Hub).
# The Docker client cannot solve browser challenges. A one-off challenge can
# clear on a quick retry, but repeated consecutive challenges indicate an
# IP-level block on the runner where burning ~1h of backoff will not recover.
CLOUDFLARE_CHALLENGE_REGEX="<title>Just a moment\.\.\.</title>|challenges\.cloudflare\.com|__cf_chl_|<title>Attention Required! \| Cloudflare</title>"
CLOUDFLARE_MAX_ATTEMPTS=3

# Error patterns (extended regex, case-insensitive) identifying a registry auth
# error. They are retried like any other error; this is only used to decide
# whether to re-run the login before the next attempt.
AUTH_ERROR_REGEX="unauthorized|authentication required|denied"

# Name of a function run (best effort) before retrying an attempt that failed
# with an auth error. Empty means nothing is run.
ON_AUTH_ERROR=""

log_cloudflare_failure() {
  local description="$1"
  local attempts="$2"
  local message="${description} failed after ${attempts} consecutive Cloudflare bot challenges. The Docker client cannot solve browser challenges, so this runner IP is likely blocked. Re-run the job to get a fresh runner IP."

  if [ -z "${DOCKERHUB_USERNAME:-}" ] || [ -z "${DOCKERHUB_TOKEN:-}" ]; then
    message="${message} Docker Hub credentials (DOCKERHUB_USERNAME and DOCKERHUB_TOKEN) were not provided, so pulls ran without Docker Hub login. Passing Docker Hub credentials reduces unauthenticated Docker Hub blocks and rate limits."
  fi

  if [ -n "${GITHUB_ACTIONS:-}" ]; then
    echo "::error::${message}"
  else
    echo "${message}"
  fi
}

retry_with_timeout() {
  local description="$1"
  local timeout_seconds="$2"
  shift 2

  local attempt=1
  local cloudflare_attempts=0
  local retry_wait_seconds
  local output_file
  local auth_error
  output_file="$(mktemp)"
  trap 'rm -f "${output_file}"' RETURN

  while true; do
    echo "${description} (attempt ${attempt}/${MAX_ATTEMPTS}, timeout ${timeout_seconds}s)..."

    # Both save the output in output_file and print it to stdout.
    # exit function if the command succeed
    if timeout "${timeout_seconds}" "$@" 2>&1 | tee "${output_file}"; then
      return 0
    fi

    for pattern in "${NON_RETRYABLE_PATTERNS[@]}"; do
      if grep -aqF "${pattern}" "${output_file}"; then
        echo "${description} failed with a non-retryable error: ${pattern}"
        return 1
      fi
    done

    auth_error=false
    if grep -aqiE "${CLOUDFLARE_CHALLENGE_REGEX}" "${output_file}"; then
      cloudflare_attempts=$((cloudflare_attempts + 1))
      echo "${description} hit a Cloudflare bot challenge (${cloudflare_attempts}/${CLOUDFLARE_MAX_ATTEMPTS})"
      if [ "${cloudflare_attempts}" -ge "${CLOUDFLARE_MAX_ATTEMPTS}" ]; then
        log_cloudflare_failure "${description}" "${cloudflare_attempts}"
        return 1
      fi
    else
      cloudflare_attempts=0
      if grep -aqiE "${AUTH_ERROR_REGEX}" "${output_file}"; then
        auth_error=true
      fi
    fi

    echo "${description} failed (attempt ${attempt}/${MAX_ATTEMPTS})"
    if [ "${attempt}" -ge "${MAX_ATTEMPTS}" ]; then
      echo "${description} failed after ${attempt} attempts"
      return 1
    fi

    retry_wait_seconds="${BACKOFF_SECONDS[attempt - 1]}"
    attempt=$((attempt + 1))

    echo "retrying in ${retry_wait_seconds}s..."
    sleep "${retry_wait_seconds}"

    if [ "${auth_error}" = true ] && [ -n "${ON_AUTH_ERROR:-}" ]; then
      # Best effort: if it fails, the next attempt will tell us whether it mattered.
      "${ON_AUTH_ERROR}" || echo "${ON_AUTH_ERROR} failed, retrying anyway"
    fi
  done
}

docker_login() {
  echo "${DOCKERHUB_TOKEN}" | docker login --username "${DOCKERHUB_USERNAME}" --password-stdin
}

relogin_to_docker_hub() {
  echo "Pull failed with an auth error, logging in to Docker Hub again..."
  timeout 60 bash -c docker_login
}

if [ -n "${DOCKERHUB_USERNAME:-}" ] && [ -n "${DOCKERHUB_TOKEN:-}" ]; then
  export -f docker_login  # makes the function docker_login available in any child process spawned from it
  retry_with_timeout "Logging in to Docker Hub" 60 bash -c docker_login
  ON_AUTH_ERROR=relogin_to_docker_hub
else
  echo "Docker Hub credentials not provided, skipping Docker Hub login"
fi

retry_with_timeout "Running docker compose pull" 900 docker compose --progress plain pull
