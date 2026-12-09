# shellcheck shell=bash
#
# Best-effort usage and crash telemetry of local runs, sourced by run.sh and build.sh.
# What is collected, where it goes, and how to turn it off: docs/execute/telemetry.md
#
# Rules for this file:
# * it must work on bash 3.2 (macOS), under `set -euo pipefail`, and never change the exit code of the caller
# * the payload is built only from values that are computed here, or that match a strict pattern
# * nothing is sent in CI, when the user opted out, or for the framework's own tests

ST_TELEMETRY_URL="https://mosaic-telemetry-logs.us1.ddbuild.io"
ST_TELEMETRY_REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

st_telemetry_source=""
st_telemetry_phase="init"
st_telemetry_start="${SECONDS}"
st_telemetry_self_test=0
# comma-separated JSON strings, each value checked against a pattern before being added
st_telemetry_scenarios=""
st_telemetry_libraries=""
st_telemetry_weblogs=""
st_telemetry_images=""
st_telemetry_script_flags=""
st_telemetry_pytest_flags=""
# extra JSON members (`,"key":value`), integers and booleans only
st_telemetry_extra=""

ST_TELEMETRY_MAX_LIST=50
ST_TELEMETRY_RUN_ID_PATTERN='^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
ST_TELEMETRY_SCENARIO_PATTERN='^[A-Z0-9_]{1,64}$'
ST_TELEMETRY_NAME_PATTERN='^[A-Za-z0-9][A-Za-z0-9_.@+-]{0,63}$'
ST_TELEMETRY_FLAG_PATTERN='^(--?|\+\+?)[A-Za-z][A-Za-z0-9_-]{0,40}$'
ST_TELEMETRY_KEY_PATTERN='^[a-z_]{1,32}$'

# 0 if telemetry may be sent
st_telemetry_enabled() {
    [[ -z "${CI:-}" && -z "${GITLAB_CI:-}" && -z "${GITHUB_ACTIONS:-}" ]] || return 1
    [[ -z "${DO_NOT_TRACK:-}" ]] || return 1
    [[ "${st_telemetry_self_test}" == 0 ]] || return 1
    case "$(printf '%s' "${SYSTEM_TESTS_TELEMETRY:-}" | tr '[:upper:]' '[:lower:]')" in
        0|false) return 1 ;;
    esac
    return 0
}

st_telemetry_uuid() {
    local id=""
    if command -v uuidgen >/dev/null 2>&1; then
        id="$(uuidgen 2>/dev/null | tr '[:upper:]' '[:lower:]')" || id=""
    elif [[ -r /proc/sys/kernel/random/uuid ]]; then
        id="$(cat /proc/sys/kernel/random/uuid 2>/dev/null)" || id=""
    fi
    if [[ ! "${id}" =~ ${ST_TELEMETRY_RUN_ID_PATTERN} ]]; then
        # not RFC 4122 compliant, but random and with the expected shape
        id="$(od -An -tx1 -N16 /dev/urandom 2>/dev/null | tr -d ' \n' |
            sed -E 's/^(.{8})(.{4})(.{4})(.{4})(.{12})$/\1-\2-\3-\4-\5/')" || id=""
    fi
    printf '%s' "${id}"
}

# st_telemetry_init SOURCE: SOURCE is run.sh or build.sh
st_telemetry_init() {
    st_telemetry_source="$1"
    st_telemetry_start="${SECONDS}"
    if [[ ! "${SYSTEM_TESTS_RUN_ID:-}" =~ ${ST_TELEMETRY_RUN_ID_PATTERN} ]]; then
        SYSTEM_TESTS_RUN_ID="$(st_telemetry_uuid)"
    fi
    export SYSTEM_TESTS_RUN_ID
}

st_telemetry_set_phase() {
    st_telemetry_phase="$1"
}

# JSON string of $1. Values are already restricted by patterns, this is a second safety net.
st_telemetry_json_string() {
    local value="$1"
    value="${value//\\/\\\\}"
    value="${value//\"/\\\"}"
    value="$(printf '%s' "${value}" | tr -d '\000-\037')"
    printf '"%s"' "${value}"
}

# st_telemetry_list_append LIST VALUE: append VALUE to LIST (a comma-separated JSON string list), once
st_telemetry_list_append() {
    local list="$1"
    local item
    item="$(st_telemetry_json_string "$2")"
    case ",${list}," in
        *",${item},"*) printf '%s' "${list}"; return 0 ;;
    esac
    local count
    count="$(printf '%s' "${list}" | tr -cd ',' | wc -c | tr -d ' ')"
    if [[ -n "${list}" && "${count}" -ge $(( ST_TELEMETRY_MAX_LIST - 1 )) ]]; then
        printf '%s' "${list}"
    elif [[ -z "${list}" ]]; then
        printf '%s' "${item}"
    else
        printf '%s,%s' "${list}" "${item}"
    fi
}

st_telemetry_add_scenario() {
    local scenario="$1"
    [[ "${scenario}" =~ ${ST_TELEMETRY_SCENARIO_PATTERN} ]] || return 0
    case "${scenario}" in
        TEST_THE_TEST|MOCK_THE_TEST|MOCK_THE_TEST_2)
            # the framework's own tests: neither this run, nor the runs it starts, report anything
            st_telemetry_self_test=1
            export SYSTEM_TESTS_TELEMETRY=0
            ;;
    esac
    st_telemetry_scenarios="$(st_telemetry_list_append "${st_telemetry_scenarios}" "${scenario}")"
}

# libraries are reported only if they exist in utils/build/docker/
st_telemetry_add_library() {
    local library="$1"
    [[ "${library}" =~ ^[a-z0-9_]{1,32}$ && -d "${ST_TELEMETRY_REPO_DIR}/utils/build/docker/${library}" ]] || return 0
    st_telemetry_libraries="$(st_telemetry_list_append "${st_telemetry_libraries}" "${library}")"
}

# weblogs are reported only if their Dockerfile exists
st_telemetry_add_weblog() {
    local library="$1"
    local weblog="$2"
    [[ "${library}" =~ ^[a-z0-9_]{1,32}$ && "${weblog}" =~ ${ST_TELEMETRY_NAME_PATTERN} ]] || return 0
    [[ -f "${ST_TELEMETRY_REPO_DIR}/utils/build/docker/${library}/${weblog}.Dockerfile" ]] || return 0
    st_telemetry_weblogs="$(st_telemetry_list_append "${st_telemetry_weblogs}" "${weblog}")"
}

# st_telemetry_add_images IMAGES: comma-separated list of build.sh images
st_telemetry_add_images() {
    local image
    local images=()
    IFS=',' read -r -a images <<< "$1"
    for image in ${images[@]+"${images[@]}"}; do
        [[ "${image}" =~ ^[a-z0-9_-]{1,32}$ ]] || continue
        st_telemetry_images="$(st_telemetry_list_append "${st_telemetry_images}" "${image}")"
    done
}

# a flag of run.sh/build.sh itself: only call it with a flag name matched by the script, never with a value
st_telemetry_add_script_flag() {
    [[ "$1" =~ ${ST_TELEMETRY_FLAG_PATTERN} ]] || return 0
    st_telemetry_script_flags="$(st_telemetry_list_append "${st_telemetry_script_flags}" "$1")"
}

# st_telemetry_add_pytest_args ARG...: record the names of options, never their values nor positional arguments
st_telemetry_add_pytest_args() {
    local arg
    local name
    for arg in "$@"; do
        [[ "${arg}" == "--" ]] && break
        case "${arg}" in
            --?*) name="${arg%%=*}" ;;
            -?*) name="${arg:0:2}" ;;  # -k, -n4, -vv
            *) continue ;;
        esac
        [[ "${name}" =~ ${ST_TELEMETRY_FLAG_PATTERN} ]] || continue
        st_telemetry_pytest_flags="$(st_telemetry_list_append "${st_telemetry_pytest_flags}" "${name}")"
    done
}

# st_telemetry_add_build_args ARG...: what build.sh builds, mirroring the parsing of utils/build/build.sh
st_telemetry_add_build_args() {
    local library="${TEST_LIBRARY:-}"
    local weblog="${WEBLOG_VARIANT:-}"
    local image_list="${BUILD_IMAGES:-}"
    while [[ "$#" -gt 0 ]]; do
        case "$1" in
            -l|--library) library="${2:-}"; st_telemetry_add_script_flag "$1"; shift ;;
            -i|--images) image_list="${2:-}"; st_telemetry_add_script_flag "$1"; shift ;;
            -w|--weblog-variant) weblog="${2:-}"; st_telemetry_add_script_flag "$1"; shift ;;
            -e|--extra-docker-args|-c|--cache-mode|-p|--docker-platform|--github-token-file|--binary-url|--binary-path|--agent-base-image)
                st_telemetry_add_script_flag "$1"; shift ;;
            -d|--docker|-s|--save-to-binaries|--list-libraries|--list-weblogs|--default-weblog|-h|--help)
                st_telemetry_add_script_flag "$1" ;;
            -*) ;;
            *) library="$1" ;;
        esac
        [[ "$#" -gt 0 ]] && shift
    done
    st_telemetry_add_library "${library}"
    st_telemetry_add_weblog "${library}" "${weblog}"
    st_telemetry_add_images "${image_list}"
    return 0
}

# st_telemetry_set_int KEY VALUE
st_telemetry_set_int() {
    [[ "$1" =~ ${ST_TELEMETRY_KEY_PATTERN} && "$2" =~ ^[0-9]{1,10}$ ]] || return 0
    st_telemetry_extra="${st_telemetry_extra},\"$1\":$2"
}

# st_telemetry_set_bool KEY 0|1
st_telemetry_set_bool() {
    [[ "$1" =~ ${ST_TELEMETRY_KEY_PATTERN} ]] || return 0
    if [[ "$2" == 1 ]]; then
        st_telemetry_extra="${st_telemetry_extra},\"$1\":true"
    else
        st_telemetry_extra="${st_telemetry_extra},\"$1\":false"
    fi
}

st_telemetry_safe_value() {
    if [[ "$1" =~ ${ST_TELEMETRY_NAME_PATTERN} ]]; then
        st_telemetry_json_string "$1"
    else
        printf 'null'
    fi
}

# st_telemetry_payload EXIT_CODE
st_telemetry_payload() {
    local rc="$1"
    [[ "${rc}" =~ ^[0-9]{1,3}$ ]] || rc=255

    local status
    case "${rc}" in
        0) status="passed" ;;
        130) status="interrupted" ;;
        137) status="killed" ;;
        143) status="terminated" ;;
        *) status="failed" ;;
    esac

    local level="info"
    [[ "${rc}" == 0 ]] || level="error"

    local git_sha
    git_sha="$(git -C "${ST_TELEMETRY_REPO_DIR}" rev-parse HEAD 2>/dev/null)" || git_sha=""
    if [[ "${git_sha}" =~ ^[0-9a-f]{40}$ ]]; then
        git_sha="\"${git_sha}\""
    else
        git_sha="null"
    fi

    local run_id="null"
    if [[ "${SYSTEM_TESTS_RUN_ID:-}" =~ ${ST_TELEMETRY_RUN_ID_PATTERN} ]]; then
        run_id="\"${SYSTEM_TESTS_RUN_ID}\""
    fi

    local python_env="other"
    if [[ -n "${IN_NIX_SHELL:-}" ]]; then
        python_env="nix"
    elif [[ -n "${VIRTUAL_ENV:-}" ]]; then
        python_env="venv"
    fi

    local source="${st_telemetry_source}"
    [[ "${source}" == "run.sh" || "${source}" == "build.sh" ]] || source="unknown"
    local phase="${st_telemetry_phase}"
    [[ "${phase}" =~ ^[a-z_]{1,32}$ ]] || phase="unknown"

    local duration=$(( SECONDS - st_telemetry_start ))
    local os
    local arch
    os="$(uname -s 2>/dev/null)" || os=""
    arch="$(uname -m 2>/dev/null)" || arch=""

    printf '{"service":"system-tests","level":"%s","msg":"system-tests %s %s","source":"%s","schema_version":1' \
        "${level}" "${source}" "${status}" "${source}"
    printf ',"run_id":%s,"git_sha":%s,"duration_s":%s,"exit_code":%s,"status":"%s","phase":"%s"' \
        "${run_id}" "${git_sha}" "${duration}" "${rc}" "${status}" "${phase}"
    printf ',"config":{"scenarios":[%s],"libraries":[%s],"weblogs":[%s],"images":[%s],"flags":[%s],"pytest_flags":[%s]%s}' \
        "${st_telemetry_scenarios}" "${st_telemetry_libraries}" "${st_telemetry_weblogs}" "${st_telemetry_images}" \
        "${st_telemetry_script_flags}" "${st_telemetry_pytest_flags}" "${st_telemetry_extra}"
    printf ',"env":{"os":%s,"arch":%s,"bash":%s,"python_env":"%s"}}' \
        "$(st_telemetry_safe_value "${os}")" "$(st_telemetry_safe_value "${arch}")" \
        "$(st_telemetry_safe_value "${BASH_VERSINFO[0]:-}.${BASH_VERSINFO[1]:-}")" "${python_env}"
}

# st_telemetry_send EXIT_CODE: fire and forget, call it from an EXIT trap
st_telemetry_send() {
    st_telemetry_enabled || return 0

    local payload
    payload="$(st_telemetry_payload "$1")" || return 0

    if [[ "${SYSTEM_TESTS_TELEMETRY_DEBUG:-}" == 1 ]]; then
        printf 'system-tests telemetry (not sent): %s\n' "${payload}" >&2
        return 0
    fi

    command -v curl >/dev/null 2>&1 || return 0
    # all output goes to /dev/null, so that a caller capturing the output of this script does not wait for curl
    printf '%s' "${payload}" | curl -s -o /dev/null --connect-timeout 0.5 -m 2 -X POST \
        -H 'Content-Type: application/json' --data-binary @- "${ST_TELEMETRY_URL}" >/dev/null 2>&1 &
    disown >/dev/null 2>&1 || true
}
