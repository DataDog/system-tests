#!/usr/bin/env bash

# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2021 Datadog, Inc.

set -eu

# set .env if exists. Allow users to keep their conf via env vars
if [[ -f "./.env" ]]; then
    source ./.env
fi

WEBLOG_VARIANT=${WEBLOG_VARIANT:-${HTTP_FRAMEWORK:-}}

readonly DOCKER_REGISTRY_CACHE_PATH="${DOCKER_REGISTRY_CACHE_PATH:-ghcr.io/datadog/system-tests}"
readonly ALIAS_CACHE_FROM="R" #read cache
readonly ALIAS_CACHE_TO="W" #write cache

readonly DEFAULT_TEST_LIBRARY=nodejs
HOST_ARCH=$(uname -m)
readonly HOST_ARCH
if [[ "$HOST_ARCH" == "arm64" || "$HOST_ARCH" == "aarch64" ]]; then
    # Temporary workaround until datadog/system-tests:proxy-v1 is published multi-arch (linux/amd64 + linux/arm64).
    readonly DEFAULT_BUILD_IMAGES=weblog,runner,proxy
else
    readonly DEFAULT_BUILD_IMAGES=weblog,runner
fi
readonly DEFAULT_DOCKER_MODE=0
readonly DEFAULT_SAVE_TO_BINARIES=0

# Define default weblog variants.
# XXX: Avoid associative arrays for Bash 3 compatibility.
readonly DEFAULT_nodejs=express4
readonly DEFAULT_python=flask-poc
readonly DEFAULT_ruby=rails72
readonly DEFAULT_golang=net-http
readonly DEFAULT_java=spring-boot
readonly DEFAULT_java_otel=spring-boot-otel
readonly DEFAULT_python_otel=flask-poc-otel
readonly DEFAULT_nodejs_otel=express4-otel
readonly DEFAULT_php=apache-mod-8.0
readonly DEFAULT_dotnet=poc
readonly DEFAULT_cpp_httpd=httpd
readonly DEFAULT_cpp_nginx=nginx
readonly DEFAULT_cpp_kong=kong
readonly DEFAULT_python_lambda=apigw-rest
readonly DEFAULT_java_lambda=java-apigw-rest
readonly DEFAULT_nodejs_lambda=nodejs-apigw-rest
readonly DEFAULT_ruby_lambda=ruby-apigw-rest
readonly DEFAULT_rust=axum
readonly DEFAULT_c=perl-mojolicious

readonly SCRIPT_NAME="${0}"
readonly SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

readonly CYAN='\033[0;36m'
readonly NC='\033[0m'
readonly WHITE_BOLD='\033[1;37m'

VALID_LIBRARIES=$(python3 utils/const/__main__.py COMPONENT_GROUPS buildable)

print_usage() {
    echo -e "${WHITE_BOLD}DESCRIPTION${NC}"
    echo -e "  Builds Docker images for weblog variants with tracers."
    echo
    echo -e "${WHITE_BOLD}USAGE${NC}"
    echo -e "  ${SCRIPT_NAME} [options...]"
    echo
    echo -e "${WHITE_BOLD}OPTIONS${NC}"
    echo -e "  ${CYAN}--library <lib>${NC}              Language of the tracer (env: TEST_LIBRARY, default: ${DEFAULT_TEST_LIBRARY})."
    echo -e "  ${CYAN}--weblog-variant <var>${NC}       Weblog variant (env: WEBLOG_VARIANT)."
    echo -e "  ${CYAN}--images <images>${NC}            Comma-separated list of images to build (env: BUILD_IMAGES, default: ${DEFAULT_BUILD_IMAGES})."
    echo -e "  ${CYAN}--docker${NC}                     Build docker image instead of local install (env: DOCKER_MODE, default: ${DEFAULT_DOCKER_MODE})."
    echo -e "  ${CYAN}--github-token-file <file>${NC}   Path to a file containing a GitHub token used for authenticated operations (e.g. cloning private repos, accessing the API)."
    echo -e "  ${CYAN}--extra-docker-args <args>${NC}   Extra arguments passed to docker build (env: EXTRA_DOCKER_ARGS)."
    echo -e "  ${CYAN}--cache-mode <mode>${NC}          Cache mode (env: DOCKER_CACHE_MODE)."
    echo -e "  ${CYAN}--docker-platform <platform>${NC} Target Docker platform."
    echo -e "  ${CYAN}--list-libraries${NC}             Lists all available libraries and exits."
    echo -e "  ${CYAN}--list-weblogs${NC}               Lists all available weblogs for a library and exits."
    echo -e "  ${CYAN}--default-weblog${NC}             Prints the name of the default weblog for a given library and exits."
    echo -e "  ${CYAN}--binary-path${NC}                Optional. Path of a directory binaries will be copied from. Should be used for local development only."
    echo -e "  ${CYAN}--binary-url${NC}                 Optional. Url of the client library redistributable. Should be used for local development only."
    echo -e "  ${CYAN}--save-to-binaries${NC}           Optional. Save image in binaries folder as a tar.zst file."
    echo -e "  ${CYAN}--help${NC}                       Prints this message and exits."
    echo
    echo -e "${WHITE_BOLD}EXAMPLES${NC}"
    echo -e "  Build default images:"
    echo -e "    ${SCRIPT_NAME}"
    echo -e "  Build images for Java and Spring Boot:"
    echo -e "    ${SCRIPT_NAME} --library java --weblog-variant spring-boot"
    echo -e "  Build default images for .NET with binary path:"
    echo -e "    ${SCRIPT_NAME} dotnet --binary-path "/mnt/c/dev/dd-trace-dotnet-linux/tmp/linux-x64""
    echo -e "  Build default images for .NET with binary url:"
    echo -e "    ${SCRIPT_NAME} ./build.sh dotnet --binary-url "https://github.com/DataDog/dd-trace-dotnet/releases/download/v2.27.0/datadog-dotnet-apm-2.27.0.tar.gz""
    echo -e "  List libraries:"
    echo -e "    ${SCRIPT_NAME} --list-libraries"
    echo -e "  List weblogs for PHP:"
    echo -e "    ${SCRIPT_NAME} --list-weblogs --library php"
    echo -e "  Print default weblog for Python:"
    echo -e "    ${SCRIPT_NAME} --default-weblog --library python"
    echo
    echo -e "More info at https://github.com/DataDog/system-tests/blob/main/docs/execute/build.md"
    echo
}

list-libraries() {
    find "${SCRIPT_DIR}/docker" -mindepth 1 -maxdepth 1 -type d | sed -e 's~.*/~~g'
}

list-weblogs() {
    find "${SCRIPT_DIR}/docker/${TEST_LIBRARY}" -maxdepth 1 -name '*.Dockerfile' -type f | sed -e 's~.*/~~g' -e 's~.Dockerfile$~~g'
}

default-weblog() {
    local var="DEFAULT_${TEST_LIBRARY}"
    if [[ -z "${!var:-}" ]]; then
        echo "ERROR: This script should not be run for the ${TEST_LIBRARY} library because it has no default weblog." >&2
        exit 1
    fi
    echo -n "${!var}"
}

run_build_command() {
    local log_file
    local exit_code
    echo "Running command: $*"
    # During development, we prefer non-verbose output in the absence of errors. This adds less clutter
    # in terminals, and saves a significant amount of useless tokens for coding agents.
    # In CI, however, we keep full logs that sometimes help troubleshooting build times.
    if [[ ${CI:-} = true ]]; then
	    "$@"
	    exit_code=$?
	    return $exit_code
    fi
    log_file=$(mktemp "${TMPDIR:-/tmp}/system-tests-build.XXXXXX")
    echo "Build log file: ${log_file}"

    set +e
    "$@" >"${log_file}" 2>&1
    exit_code=$?
    set -e

    if [ "${exit_code}" -eq 0 ]; then
        rm -f "${log_file}"
        return 0
    fi
    echo "Build command failed: $*" >&2
    cat "${log_file}" >&2
    return "${exit_code}"
}

build() {

    echo "=================================="
    echo "build images for system tests"
    echo ""
    echo "BUILD_IMAGES:      $BUILD_IMAGES"
    echo "EXTRA_DOCKER_ARGS: $EXTRA_DOCKER_ARGS"
    echo ""

    # Issues with Mac M1 arm64 arch. This patch is intended to affect Mac M1 only.
    ARCH=$(uname -m | sed 's/x86_//;s/i[3-6]86/32/')

    case $ARCH in
    arm64|aarch64) DOCKER_PLATFORM_ARGS="${DOCKER_PLATFORM:-"--platform linux/arm64/v8"}";;
    *)             DOCKER_PLATFORM_ARGS="${DOCKER_PLATFORM:-"--platform linux/amd64"}";;
    esac

    # Build images
    for IMAGE_NAME in $(echo $BUILD_IMAGES | sed "s/,/ /g")
    do

        echo "-----------------------"
        echo Build $IMAGE_NAME
        if [[ $IMAGE_NAME == runner ]] && [[ $DOCKER_MODE != 1 ]]; then
            if [[ -z "${IN_NIX_SHELL:-}" ]]; then
                # Homebrew/Python upgrades can invalidate an existing venv.
                # If the interpreter is broken, recreate the venv automatically.
                if [ -d "venv/" ] && ! venv/bin/python -V >/dev/null 2>&1
                then
                    echo "Existing venv is broken. Recreating it."
                    rm -rf venv
                fi

                # venv/requirements.txt is written only once pip install has completed. If it's missing,
                # a previous install was interrupted (e.g. killed by timeout), and the venv may contain
                # half-installed packages that pip considers installed. Recreate it.
                if [ -d "venv/" ] && [ ! -f "venv/requirements.txt" ]
                then
                    echo "Existing venv is incomplete. Recreating it."
                    rm -rf venv
                fi

                if [ ! -d "venv/" ]
                then
                    echo "Build virtual env"
                    if ! command -v python3.12 &> /dev/null
                    then
                        echo "ERROR: python3.12 is required to run system-tests, and was not found." >&2
                        echo "Install python 3.12 (see README.md), then run: ./build.sh -i runner" >&2
                        exit 1
                    fi
                    python3.12 -m venv venv --copies
                fi
                source venv/bin/activate
                # remove the completion marker before any change to the venv, it's written back only if the install succeeds
                rm -f venv/requirements.txt
                run_build_command python -m pip install --upgrade pip setuptools==75.8.0
            fi
            run_build_command python -m pip install -e .
            if [[ -d "venv/" ]]; then
                cp requirements.txt venv/requirements.txt
            fi


        elif [[ $IMAGE_NAME == runner ]] && [[ $DOCKER_MODE == 1 ]]; then
            run_build_command docker buildx build \
                --build-arg BUILDKIT_INLINE_CACHE=1 \
                --load \
                --progress=plain \
                -f utils/build/docker/runner.Dockerfile \
                -t system_tests/runner \
                $EXTRA_DOCKER_ARGS \
                .

        elif [[ $IMAGE_NAME == proxy ]]; then
            run_build_command docker buildx build \
                --build-arg BUILDKIT_INLINE_CACHE=1 \
                --load \
                --progress=plain \
                -f utils/build/docker/proxy.Dockerfile \
                -t datadog/system-tests:proxy-v1 \
                $EXTRA_DOCKER_ARGS \
                .

        elif [[ $IMAGE_NAME == agent ]]; then
            echo "Building agent is not needed anymore, system-tests now use directly the agent image from docker hub."

        elif [[ $IMAGE_NAME == weblog ]]; then
            clean-binaries() {
                find . -mindepth 1 -type d -exec rm -rf {} +
                find . ! -name 'README.md' -type f -exec rm -f {} +
            }

            if [[ ! -d "${SCRIPT_DIR}/docker/${TEST_LIBRARY}" ]]; then
                echo "Library ${TEST_LIBRARY} not found"
                echo "Available libraries: $(echo $(list-libraries))"
                exit 1
            fi

            WEBLOG_VARIANT="${WEBLOG_VARIANT:-$(default-weblog)}"

            if [[ (-n "$WEBLOG_VARIANT") && (! -f "${SCRIPT_DIR}/docker/${TEST_LIBRARY}/${WEBLOG_VARIANT}.Dockerfile") ]]; then
                echo "Variant ${WEBLOG_VARIANT} for library ${TEST_LIBRARY} not found"
                echo "Available weblog variants for ${TEST_LIBRARY}: $(echo $(list-weblogs))"
                exit 1
            fi

            echo "TEST_LIBRARY:      $TEST_LIBRARY"
            echo "WEBLOG_VARIANT:    $WEBLOG_VARIANT"

            if ! [[ -z "$BINARY_URL" ]]; then
                cd binaries
                clean-binaries
                curl --retry 3 --retry-delay 5 --retry-connrefused --retry-all-errors -fL -O $BINARY_URL
                cd ..
            fi

            if ! [[ -z "$BINARY_PATH" ]]; then
                cd binaries
                clean-binaries
                cp -r $BINARY_PATH/* ./
                cd ..
            fi

            # keep this name consistent with WeblogContainer.get_image_list()
            BINARIES_FILENAME=binaries/${TEST_LIBRARY}-${WEBLOG_VARIANT}-weblog.tar.zst
            # Left by a previous build (of any weblog) killed mid-save: remove them so they're not copied into the build context
            rm -f binaries/*-weblog.tar.zst.tmp

            if [ -f "$BINARIES_FILENAME" ]; then
                echo "Loading image from $BINARIES_FILENAME"
                zstd -d -c "$BINARIES_FILENAME" | docker load
            else

                if [[ $TEST_LIBRARY == python ]]; then
                    DOCKER_PLATFORM_ARGS="${DOCKER_PLATFORM:-"--platform linux/amd64"}"
                fi
                # dd-trace-py compilation if required
                if [[ $TEST_LIBRARY == python ]] && [[ -d "binaries/dd-trace-py" ]]; then
                    echo "Compiling dd-trace-py"

                    # Choose Python version based on weblog variant
                    case "$WEBLOG_VARIANT" in
                        flask-poc|django-poc|fastapi|uds-flask|uwsgi-poc)
                            PYTHON_VERSION="3.11"
                            ;;
                        python3.12)
                            PYTHON_VERSION="3.12"
                            ;;
                        django-py3.13)
                            PYTHON_VERSION="3.13"
                            ;;
                        tornado|aiohttp)
                            PYTHON_VERSION="3.14"
                            ;;
                        *)
                            echo "Error: Unknown weblog variant, python version could not be determined" >&2
                            exit 1
                            ;;
                    esac

                    echo "Using Python version: $PYTHON_VERSION"
                    run_build_command docker run ${DOCKER_PLATFORM_ARGS} -v ./binaries/:/app -w /app ghcr.io/datadog/dd-trace-py/testrunner bash -c "pyenv global $PYTHON_VERSION; pip wheel --no-deps -w . /app/dd-trace-py"
                fi

                DOCKERFILE=utils/build/docker/${TEST_LIBRARY}/${WEBLOG_VARIANT}.Dockerfile
                BASE_IMAGE_CONTEXT_ARGS=()
                BASE_IMAGE_CONTEXTS=$(python3 utils/scripts/resolve-base-images-contexts.py --build-contexts "$DOCKERFILE")
                if [[ -n "$BASE_IMAGE_CONTEXTS" ]]; then
                    while IFS= read -r base_image_context; do
                        BASE_IMAGE_CONTEXT_ARGS+=(--build-context "$base_image_context")
                    done <<< "$BASE_IMAGE_CONTEXTS"
                fi

                # When the image mirror is enabled, create (or reuse) a buildx
                # builder whose buildkitd daemon is configured to redirect all
                # FROM pulls through registry.ddbuild.io/system-tests/mirror, and
                # runs from the mirrored buildkit image (see utils/_context/_mirror_builder.py).
                # That redirection resolves tags, so the mirrored FROM images are also
                # pinned to their locked digest in the mirror, as named build contexts.
                MIRROR_BUILDER_ARG=""
                if [[ "${USE_IMAGE_MIRROR:-}" =~ ^(1|true|yes)$ ]]; then
                    MIRROR_BUILDER=$(python3 utils/scripts/ensure-mirror-builder.py)
                    MIRROR_BUILDER_ARG="--builder ${MIRROR_BUILDER}"

                    MIRROR_CONTEXTS=$(python3 utils/scripts/resolve-mirror-contexts.py "$DOCKERFILE")
                    if [[ -n "$MIRROR_CONTEXTS" ]]; then
                        while IFS= read -r mirror_context; do
                            BASE_IMAGE_CONTEXT_ARGS+=(--build-context "$mirror_context")
                        done <<< "$MIRROR_CONTEXTS"
                    fi
                fi

                GITHUB_TOKEN_SECRET_ARG=""
                C_PACKAGE_BUILD_ARGS=()

                if [[ $TEST_LIBRARY == c ]]; then
                    if [[ -f binaries/c-library-image ]]; then
                        C_PACKAGE_BUILD_ARGS+=(--build-arg "DD_TRACE_C_IMAGE=$(<binaries/c-library-image)")
                    fi
                    if [[ -f binaries/c-injector-image ]]; then
                        C_PACKAGE_BUILD_ARGS+=(--build-arg "AUTO_INJECT_IMAGE=$(<binaries/c-injector-image)")
                    fi
                fi

                if [ -n "${GITHUB_TOKEN_FILE:-}" ]; then
                    if [ ! -f "$GITHUB_TOKEN_FILE" ]; then
                        echo "Error: GitHub token file not found at $GITHUB_TOKEN_FILE" >&2
                        exit 1
                    fi

                    echo "Using GitHub token from $GITHUB_TOKEN_FILE"
                    GITHUB_TOKEN_SECRET_ARG="--secret id=github_token,src=$GITHUB_TOKEN_FILE"
                fi

                CACHE_TO=
                CACHE_FROM=
                if [[ "$DOCKER_CACHE_MODE" == *"$ALIAS_CACHE_FROM"* ]]; then
                    echo "Setting remote cache for read"
                    CACHE_FROM="--cache-from type=registry,ref=${DOCKER_REGISTRY_CACHE_PATH}/${WEBLOG_VARIANT}:cache"
                fi
                if [[ "$DOCKER_CACHE_MODE" == *"$ALIAS_CACHE_TO"* ]]; then
                    echo "Setting remote cache for write"
                    CACHE_TO="--cache-to type=registry,ref=${DOCKER_REGISTRY_CACHE_PATH}/${WEBLOG_VARIANT}:cache"
                fi

                run_build_command docker buildx build \
                    --build-arg BUILDKIT_INLINE_CACHE=1 \
                    --load \
                    --progress=plain \
                    ${DOCKER_PLATFORM_ARGS} \
                    ${GITHUB_TOKEN_SECRET_ARG} \
                    "${C_PACKAGE_BUILD_ARGS[@]}" \
                    "${BASE_IMAGE_CONTEXT_ARGS[@]}" \
                    -f ${DOCKERFILE} \
                    --label "system-tests-library=${TEST_LIBRARY}" \
                    --label "system-tests-weblog-variant=${WEBLOG_VARIANT}" \
                    -t system_tests/weblog \
                    $CACHE_TO \
                    $CACHE_FROM \
                    $MIRROR_BUILDER_ARG \
                    $EXTRA_DOCKER_ARGS \
                    .

                if test -f "binaries/waf_rule_set.json"; then

                    run_build_command docker buildx build \
                        --build-arg BUILDKIT_INLINE_CACHE=1 \
                        --load \
                        --progress=plain \
                        ${DOCKER_PLATFORM_ARGS} \
                        -f utils/build/docker/overwrite_waf_rules.Dockerfile \
                        -t system_tests/weblog \
                        $MIRROR_BUILDER_ARG \
                        $EXTRA_DOCKER_ARGS \
                        .
                fi

                # The version of the tracer installed in the image, as its healthcheck reports it, written at build time
                LIBRARY_VERSION=$(docker run --rm ${DOCKER_PLATFORM_ARGS} --entrypoint cat system_tests/weblog \
                    /binaries/SYSTEM_TESTS_LIBRARY_VERSION | head -n 1 | tr -d '[:space:]' || true)
                if [[ -z "$LIBRARY_VERSION" ]]; then
                    echo "The weblog image has no /binaries/SYSTEM_TESTS_LIBRARY_VERSION file, it can't be labelled" >&2
                    exit 1
                fi
                echo "Labelling the weblog image with library version $LIBRARY_VERSION"
                # Not on the mirror builder: it has its own image store, and can't see the image just loaded in the daemon
                echo "FROM system_tests/weblog" | run_build_command docker buildx build \
                    --load \
                    --progress=plain \
                    ${DOCKER_PLATFORM_ARGS} \
                    --label "system-tests-library-version=${LIBRARY_VERSION}" \
                    -t system_tests/weblog \
                    -

                if [[ $SAVE_TO_BINARIES == 1 ]]; then
                    echo "Saving image to $BINARIES_FILENAME"
                    # Write to a temp file, then rename: if this attempt is killed mid-save (e.g. by the
                    # timeout in build.sh), the next attempt must not find and load a truncated file.
                    (set -o pipefail; docker save system_tests/weblog | zstd > "$BINARIES_FILENAME.tmp")
                    mv "$BINARIES_FILENAME.tmp" "$BINARIES_FILENAME"
                fi
            fi
        elif [[ $IMAGE_NAME == lambda-proxy ]]; then
            run_build_command docker buildx build \
                --build-arg BUILDKIT_INLINE_CACHE=1 \
                --load \
                --progress=plain \
                -f utils/build/docker/lambda-proxy.Dockerfile \
                -t datadog/system-tests:lambda-proxy-v1 \
                $EXTRA_DOCKER_ARGS \
                .
        else
            echo "Don't know how to build $IMAGE_NAME"
            exit 1
        fi
    done
}

# Main
COMMAND=build

while [[ "$#" -gt 0 ]]; do
    case $1 in
        -l|--library) TEST_LIBRARY="$2"; shift ;;
        -i|--images) BUILD_IMAGES="$2"; shift ;;
        -d|--docker) DOCKER_MODE=1;;
        -w|--weblog-variant) WEBLOG_VARIANT="$2"; shift ;;
        -e|--extra-docker-args) EXTRA_DOCKER_ARGS="$2"; shift ;;
        -c|--cache-mode) DOCKER_CACHE_MODE="$2"; shift ;;
        -p|--docker-platform) DOCKER_PLATFORM="--platform $2"; shift ;;
        -s|--save-to-binaries) SAVE_TO_BINARIES=1 ;;
        --github-token-file) GITHUB_TOKEN_FILE="$2"; shift ;;
        --binary-url) BINARY_URL="$2"; shift ;;
        --binary-path) BINARY_PATH="$2"; shift ;;
        --list-libraries) COMMAND=list-libraries ;;
        --list-weblogs) COMMAND=list-weblogs ;;
        --default-weblog) COMMAND=default-weblog ;;
        -h|--help) print_usage; exit 0 ;;
        --agent-base-image) AGENT_BASE_IMAGE="$2"; shift ;;  # deprecated
        *)
            if [[ "$1" =~ ^(${VALID_LIBRARIES})$ ]]; then
                TEST_LIBRARY="$1"
            else
                echo "Invalid argument: ${1:-}"; echo; print_usage; exit 1
            fi
            ;;
    esac
    shift
done

# Set defaults
DOCKER_CACHE_MODE="${DOCKER_CACHE_MODE:-}"
EXTRA_DOCKER_ARGS="${EXTRA_DOCKER_ARGS:-}"
DOCKER_PLATFORM="${DOCKER_PLATFORM:-}"
DOCKER_MODE="${DOCKER_MODE:-${DEFAULT_DOCKER_MODE}}"
SAVE_TO_BINARIES="${SAVE_TO_BINARIES:-${DEFAULT_SAVE_TO_BINARIES}}"
BUILD_IMAGES="${BUILD_IMAGES:-${DEFAULT_BUILD_IMAGES}}"
TEST_LIBRARY="${TEST_LIBRARY:-${DEFAULT_TEST_LIBRARY}}"
BINARY_PATH="${BINARY_PATH:-}"
BINARY_URL="${BINARY_URL:-}"
GITHUB_TOKEN_FILE="${GITHUB_TOKEN_FILE:-}"

"${COMMAND}"
