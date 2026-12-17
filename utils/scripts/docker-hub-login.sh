#!/usr/bin/env bash
# Log in to Docker Hub with $DOCKER_LOGIN / $DOCKER_LOGIN_PASS, retrying with backoff.
#
# auth.docker.io sometimes answers with a Cloudflare challenge ("Just a moment...") or a
# transient 403/429/5xx: a single attempt fails the job. Wrong credentials fail fast, a retry
# can't fix them. Override the delays (seconds, space-separated) with DOCKER_HUB_LOGIN_DELAYS.

set -euo pipefail

if [[ -z "${DOCKER_LOGIN:-}" || -z "${DOCKER_LOGIN_PASS:-}" ]]; then
    echo "DOCKER_LOGIN and DOCKER_LOGIN_PASS must be set" >&2
    exit 1
fi

read -r -a delays <<< "${DOCKER_HUB_LOGIN_DELAYS:-10 30 60}"
attempts=$((${#delays[@]} + 1))

for ((attempt = 1; attempt <= attempts; attempt++)); do
    if output=$(printf '%s' "$DOCKER_LOGIN_PASS" | docker login --username "$DOCKER_LOGIN" --password-stdin 2>&1); then
        echo "$output"
        exit 0
    fi
    echo "Docker Hub login failed (attempt $attempt/$attempts): $output" >&2
    if grep -qi "incorrect username or password" <<< "$output"; then
        exit 1
    fi
    if ((attempt < attempts)); then
        delay=${delays[attempt - 1]}
        echo "Retrying in ${delay}s" >&2
        sleep "$delay"
    fi
done
exit 1
