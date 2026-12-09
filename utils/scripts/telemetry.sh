# shellcheck shell=bash
# Best-effort usage and crash telemetry of local runs, sourced by run.sh and build.sh: see docs/execute/telemetry.md
# It must work on bash 3.2 under `set -euo pipefail`, and never change the exit code of the caller.
# Every value of the payload is computed here, or matches a strict pattern.

st_telemetry_repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
st_telemetry_start="${SECONDS}"
st_telemetry_source="unknown"
st_telemetry_phase="init"
st_telemetry_scenarios=""
st_telemetry_uuid_re='^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'

# 0 when telemetry may be sent: not in CI, and the user did not opt out
st_telemetry_enabled() {
    [[ -z "${CI:-}${GITLAB_CI:-}${GITHUB_ACTIONS:-}${DO_NOT_TRACK:-}" ]] || return 1
    case "$(printf '%s' "${SYSTEM_TESTS_TELEMETRY:-}" | tr '[:upper:]' '[:lower:]')" in
        0|false) return 1 ;;
    esac
}

# st_telemetry_init run.sh|build.sh: the run id is shared with the reports of child processes
st_telemetry_init() {
    [[ "$1" != "run.sh" && "$1" != "build.sh" ]] || st_telemetry_source="$1"
    if [[ ! "${SYSTEM_TESTS_RUN_ID:-}" =~ ${st_telemetry_uuid_re} ]]; then
        SYSTEM_TESTS_RUN_ID="$(uuidgen 2>/dev/null | tr '[:upper:]' '[:lower:]')" || SYSTEM_TESTS_RUN_ID=""
        if [[ ! "${SYSTEM_TESTS_RUN_ID}" =~ ${st_telemetry_uuid_re} ]]; then
            SYSTEM_TESTS_RUN_ID="$(cat /proc/sys/kernel/random/uuid 2>/dev/null)" || SYSTEM_TESTS_RUN_ID=""
        fi
    fi
    export SYSTEM_TESTS_RUN_ID
}

st_telemetry_set_phase() {
    st_telemetry_phase="$1"
}

st_telemetry_add_scenario() {
    [[ "$1" =~ ^[A-Z0-9_]{1,64}$ ]] || return 0
    case "$1" in
        # the framework's own tests: neither this run nor the runs it starts report anything
        TEST_THE_TEST|MOCK_THE_TEST|MOCK_THE_TEST_2) export SYSTEM_TESTS_TELEMETRY=0 ;;
    esac
    case ",${st_telemetry_scenarios}," in
        *",\"$1\","*) ;;
        *) st_telemetry_scenarios="${st_telemetry_scenarios:+${st_telemetry_scenarios},}\"$1\"" ;;
    esac
}

# st_telemetry_json VALUE PATTERN: VALUE as a JSON string if it matches PATTERN, null otherwise
st_telemetry_json() {
    if [[ "$1" =~ $2 ]]; then printf '"%s"' "$1"; else printf 'null'; fi
}

# st_telemetry_send EXIT_CODE: call it from an EXIT trap. curl runs detached, its output goes to /dev/null.
st_telemetry_send() {
    st_telemetry_enabled || return 0
    local rc="$1" status="failed" level="error" sha python_env="other" payload
    [[ "${rc}" =~ ^[0-9]{1,3}$ ]] || rc=255
    case "${rc}" in
        0) status="passed"; level="info" ;;
        130) status="interrupted" ;;
        137) status="killed" ;;
    esac
    sha="$(git -C "${st_telemetry_repo}" rev-parse HEAD 2>/dev/null)" || sha=""
    if [[ -n "${IN_NIX_SHELL:-}" ]]; then python_env="nix"; elif [[ -n "${VIRTUAL_ENV:-}" ]]; then python_env="venv"; fi
    payload="$(printf '{"service":"system-tests","level":"%s","msg":"system-tests %s %s","source":"%s","run_id":%s,"git_sha":%s,"duration_s":%d,"exit_code":%d,"status":"%s","phase":%s,"config":{"scenarios":[%s]},"env":{"os":%s,"arch":%s,"python_env":"%s"}}' \
        "${level}" "${st_telemetry_source}" "${status}" "${st_telemetry_source}" \
        "$(st_telemetry_json "${SYSTEM_TESTS_RUN_ID:-}" "${st_telemetry_uuid_re}")" "$(st_telemetry_json "${sha}" '^[0-9a-f]{40}$')" \
        "$(( SECONDS - st_telemetry_start ))" "${rc}" "${status}" "$(st_telemetry_json "${st_telemetry_phase}" '^[a-z_]{1,32}$')" \
        "${st_telemetry_scenarios}" "$(st_telemetry_json "$(uname -s)" '^[A-Za-z0-9_.-]{1,32}$')" \
        "$(st_telemetry_json "$(uname -m)" '^[A-Za-z0-9_.-]{1,32}$')" "${python_env}")" || return 0

    if [[ "${SYSTEM_TESTS_TELEMETRY_DEBUG:-}" == 1 ]]; then
        printf 'system-tests telemetry (not sent): %s\n' "${payload}" >&2
    elif command -v curl >/dev/null 2>&1; then
        printf '%s' "${payload}" | curl -s -o /dev/null --connect-timeout 0.5 -m 2 -X POST \
            -H 'Content-Type: application/json' --data-binary @- https://mosaic-telemetry-logs.us1.ddbuild.io \
            >/dev/null 2>&1 &
        disown >/dev/null 2>&1 || true
    fi
}
