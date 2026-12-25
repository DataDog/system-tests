#!/usr/bin/env bash

# Unless explicitly stated otherwise all files in this repository are licensed under the the Apache License Version 2.0.
# This product includes software developed at Datadog (https://www.datadoghq.com/).
# Copyright 2021 Datadog, Inc.


##########################################################################################
# The purpose of this script is to download the latest development version of a component.
#
# Binaries sources:
#
# * Agent:         Docker hub datadog/agent-dev:master-py3 (and master-py3-full for the full agent)
# * cpp_httpd:     Github action artifact
# * Golang:        github.com/DataDog/dd-trace-go/v2@main
# * .NET:          ghcr.io/datadog/dd-trace-dotnet
# * Java:          S3
# * Java Lambda:   S3 (same binary as Java)
# * PHP:           S3 (dev/branches) / ghcr.io/datadog/dd-trace-php (prod)
# * Node.js:       Direct from github source
# * Node.js Lambda: Fetch from GitHub Actions artifact
# * C++:           Direct from github source
# * Python:        S3 https://dd-trace-py-builds.s3.amazonaws.com/<GIT_REF>/index.html
# * Ruby:          Direct from github source
# * WAF:           Direct from github source, but not working, as this repo is now private
# * Python Lambda: Fetch from GitHub Actions artifact
# * Ruby Lambda:   Clone locally the github repo
# * Rust:          Clone locally the github repo
##########################################################################################

set -eu

# A GET whose response is printed, retried on any error. Through a file: curl can't reset what it already wrote on
# stdout, so a retry after a partial transfer would print the response twice
curl_get() {
    local output status=0
    output=$(mktemp)
    curl --retry 3 --retry-delay 5 --retry-connrefused --retry-all-errors --output "$output" "$@" || status=$?
    if [ "$status" = 0 ]; then
        cat "$output"
    fi
    rm -f "$output"
    return "$status"
}

assert_version_is_dev() {

  if [ "$VERSION" = 'dev' ]; then
    return 0
  fi

  echo "Don't know how to load version $VERSION for $TARGET"

  exit 1
}

assert_target_branch_is_not_set() {

  if [[ -z "${LIBRARY_TARGET_BRANCH:-}" ]]; then
    return 0
  fi

  echo "It is not possible to specify the '$LIBRARY_TARGET_BRANCH' target branch for $TARGET library yet"

  exit 1
}

ghcr_login_if_token_set() {
  if [ -n "$GITHUB_TOKEN" ]; then
    echo "Log to GHCR with token"
    echo "$GITHUB_TOKEN" | docker login ghcr.io --password-stdin -u "actor"  # username is ignored
  fi
}

resolve_github_branch_sha() {
    local repository="$1"
    local branch="$2"
    local encoded_branch
    local response
    local sha

    encoded_branch=$(jq -rn --arg value "$branch" '$value | @uri')
    if ! response=$(curl_get --fail --location --silent --show-error \
        "${GITHUB_AUTH_HEADER[@]}" \
        "https://api.github.com/repos/${repository}/branches/${encoded_branch}"); then
        echo "Unable to resolve branch '${branch}' in ${repository}" >&2
        exit 1
    fi

    sha=$(jq -r '.commit.sha // empty' <<< "$response")
    if [[ ! "$sha" =~ ^[0-9a-f]{40}$ ]]; then
        echo "Branch '${branch}' in ${repository} did not resolve to a commit SHA" >&2
        exit 1
    fi

    printf '%s' "$sha"
}

# Last commit of a branch of a public repository, through git (no GitHub API: no token, no API rate limit), retried
resolve_git_branch_sha() {
    local repository="$1"
    local branch="$2"
    local output
    local sha

    for attempt in 1 2 3 4; do
        if output=$(git ls-remote "$repository" "refs/heads/${branch}"); then
            sha=$(printf '%s\n' "$output" | awk 'NR == 1 { print $1 }')
            if [[ ! "$sha" =~ ^[0-9a-f]{40}$ ]]; then
                echo "Branch '${branch}' not found in ${repository}" >&2
                exit 1
            fi
            printf '%s' "$sha"
            return 0
        fi
        if [ "$attempt" -lt 4 ]; then
            echo "git ls-remote ${repository} failed (attempt ${attempt}/4), retrying in 5s" >&2
            sleep 5
        fi
    done

    echo "Unable to resolve branch '${branch}' in ${repository}" >&2
    exit 1
}

validate_oci_image() {
    local image="$1"

    if ! docker manifest inspect "$image" >/dev/null; then
        echo "OCI package does not exist or is not accessible: ${image}" >&2
        exit 1
    fi
}

get_github_action_artifact() {
    rm -rf artifacts artifacts.zip

    SLUG=$1
    WORKFLOW=$2
    BRANCH=$3
    ARTIFACT_NAME=$4
    PATTERN=$5
    IGNORE_FAILED_WORKFLOW=${6:-true}  # 6th arg, with default "true"

    # query filter seems not to be working ??
    WORKFLOWS=$(curl_get --silent --fail --show-error -H "Authorization: token $GITHUB_TOKEN" "https://api.github.com/repos/$SLUG/actions/workflows/$WORKFLOW/runs?per_page=100")

    if [ "$IGNORE_FAILED_WORKFLOW" = "true" ]; then
        QUERY="[.workflow_runs[] | select(.conclusion != \"failure\" and .head_branch == \"$BRANCH\" and .status == \"completed\")][0]"
    else
        QUERY="[.workflow_runs[] | select(.head_branch == \"$BRANCH\" and .status == \"completed\")][0]"
    fi

    # this wil fail if there are more than 100 artifacts
    ARTIFACT_URL=$(echo "$WORKFLOWS" | jq -r "$QUERY | .artifacts_url")
    ARTIFACT_URL="$ARTIFACT_URL?per_page=100"

    HTML_URL=$(echo "$WORKFLOWS" | jq -r "$QUERY | .html_url")
    echo "Load artifacts for $HTML_URL"
    ARTIFACTS=$(curl_get --fail --silent -H "Authorization: token $GITHUB_TOKEN" "$ARTIFACT_URL")
    ARCHIVE_URL=$(echo "$ARTIFACTS" | jq -r --arg ARTIFACT_NAME "$ARTIFACT_NAME" '.artifacts | map(select(.name | contains($ARTIFACT_NAME))) | .[0].archive_download_url')
    echo "Load archive $ARCHIVE_URL"

    curl --retry 3 --retry-delay 5 --retry-connrefused --retry-all-errors --fail -H "Authorization: token $GITHUB_TOKEN" --output artifacts.zip -L "$ARCHIVE_URL"

    mkdir -p artifacts/
    unzip artifacts.zip -d artifacts/

    find artifacts/ -type f -name "$PATTERN" -exec cp '{}' . ';'

    rm -rf artifacts artifacts.zip
}

get_github_release_asset() {
    SLUG=$1
    PATTERN=$2

    release=$(curl_get --silent --fail --show-error -H "Authorization: token $GITHUB_TOKEN" "https://api.github.com/repos/$SLUG/releases/latest")

    name=$(echo "$release" | jq -r ".assets[].name | select(test(\"$PATTERN\"))")
    url=$(echo "$release" | jq -r ".assets[].browser_download_url | select(test(\"$PATTERN\"))")

    echo "Load $url"

    curl --retry 3 --retry-delay 5 --retry-connrefused --retry-all-errors --fail -H "Authorization: token $GITHUB_TOKEN" --output "$name" -L "$url"
}

if test -f ".env"; then
    # shellcheck source=/dev/null
    source .env
fi

TARGET=$1
VERSION=${2:-'dev'}

GITHUB_TOKEN="${GITHUB_TOKEN:-}"
GITHUB_AUTH_HEADER=()
if [ -n "$GITHUB_TOKEN" ]; then
  GITHUB_AUTH_HEADER=(-H "Authorization: Bearer $GITHUB_TOKEN")
fi

echo "Load $VERSION binary for $TARGET"

cd "${BINARIES_DIR:-binaries}/"

if [ "$TARGET" = "c" ]; then
    if [ "$VERSION" = "prod" ]; then
        if [[ -n "${LIBRARY_TARGET_BRANCH:-}" || -n "${AUTO_INJECT_TARGET_BRANCH:-}" ]]; then
            echo "Target branches can only be used with the development c packages" >&2
            exit 1
        fi

        C_LIBRARY_IMAGE="install.datadoghq.com/apm-library-c-package:latest"
        C_INJECTOR_IMAGE="install.datadoghq.com/apm-inject-package:latest"
    elif [ "$VERSION" = "dev" ]; then
        if [[ -n "${LIBRARY_TARGET_BRANCH:-}" ]]; then
            C_LIBRARY_SHA=$(resolve_github_branch_sha "DataDog/dd-trace-c" "$LIBRARY_TARGET_BRANCH")
            C_LIBRARY_IMAGE="installtesting.datad0g.com/apm-library-c-package:${C_LIBRARY_SHA}"
        else
            C_LIBRARY_IMAGE="install.datadoghq.com/apm-library-c-package:latest"
        fi

        if [[ -n "${AUTO_INJECT_TARGET_BRANCH:-}" ]]; then
            C_INJECTOR_SHA=$(resolve_github_branch_sha "DataDog/auto_inject" "$AUTO_INJECT_TARGET_BRANCH")
            C_INJECTOR_IMAGE="installtesting.datad0g.com/apm-inject-package:${C_INJECTOR_SHA}"
        else
            C_INJECTOR_IMAGE="install.datadoghq.com/apm-inject-package:latest"
        fi
    else
        echo "Don't know how to load version $VERSION for $TARGET" >&2
        exit 1
    fi

    validate_oci_image "$C_LIBRARY_IMAGE"
    validate_oci_image "$C_INJECTOR_IMAGE"

    printf '%s\n' "$C_LIBRARY_IMAGE" > c-library-image
    printf '%s\n' "$C_INJECTOR_IMAGE" > c-injector-image
    echo "Using dd-trace-c package ${C_LIBRARY_IMAGE}"
    echo "Using auto-inject package ${C_INJECTOR_IMAGE}"

elif [ "$TARGET" = "java" ] || [ "$TARGET" = "java_lambda" ]; then
    assert_version_is_dev

    LIBRARY_TARGET_BRANCH="${LIBRARY_TARGET_BRANCH:-master}"

    curl --retry 3 --retry-delay 5 --retry-connrefused --retry-all-errors --fail --location --silent --show-error --output dd-java-agent.jar "https://s3.us-east-1.amazonaws.com/dd-trace-java-builds/${LIBRARY_TARGET_BRANCH}/dd-java-agent.jar"

    if [ "$TARGET" = "java" ]; then
        # The provider must match the development agent, rather than the latest Maven release.
        curl --retry 3 --retry-delay 5 --retry-connrefused --retry-all-errors --fail --location --silent --show-error --output dd-openfeature.jar "https://s3.us-east-1.amazonaws.com/dd-trace-java-builds/${LIBRARY_TARGET_BRANCH}/dd-openfeature.jar"
    fi

elif [ "$TARGET" = "dotnet" ]; then
    assert_version_is_dev

    LIBRARY_TARGET_BRANCH="${LIBRARY_TARGET_BRANCH:-latest_snapshot}"
    # Normalize branch name for image tag: replace '/' with '_'
    NORMALIZED_BRANCH=$(echo "$LIBRARY_TARGET_BRANCH" | sed 's/\//_/g')

    rm -rf ./*.tar.gz
    ghcr_login_if_token_set

    ../utils/scripts/docker_base_image.sh "ghcr.io/datadog/dd-trace-dotnet/dd-trace-dotnet:${NORMALIZED_BRANCH}" .

elif [ "$TARGET" = "python" ]; then
    assert_version_is_dev

    LIBRARY_TARGET_BRANCH="${LIBRARY_TARGET_BRANCH:-main}"
    echo "Using $LIBRARY_TARGET_BRANCH in S3 for DataDog/dd-trace-py"
    echo "$LIBRARY_TARGET_BRANCH" > python-load-from-s3

elif [ "$TARGET" = "ruby" ]; then
    assert_version_is_dev

    LIBRARY_TARGET_BRANCH="${LIBRARY_TARGET_BRANCH:-master}"
    echo "gem 'datadog', require: 'datadog/auto_instrument', git: 'https://github.com/Datadog/dd-trace-rb.git', branch: '$LIBRARY_TARGET_BRANCH'" > ruby-load-from-bundle-add
    echo "Using $(cat ruby-load-from-bundle-add)"

elif [ "$TARGET" = "php" ]; then
    NORMALIZED_BRANCH=""
    if [ "${VERSION:-}" = 'prod' ]; then
        if [ -n "${LIBRARY_TARGET_BRANCH:-}" ]; then
            echo "Target branches can only be used with the development php packages" >&2
            exit 1
        fi
    elif [ "${VERSION:-}" = 'dev' ]; then
        if [ -n "${LIBRARY_TARGET_BRANCH:-}" ] && [ "${LIBRARY_TARGET_BRANCH}" != "master" ]; then
            # Match dd-trace-php's "publish bundles for system tests" branch slug normalization across Linux and macOS.
            NORMALIZED_BRANCH=$(printf '%s' "$LIBRARY_TARGET_BRANCH" | LC_ALL=C tr '[:upper:]' '[:lower:]' | LC_ALL=C sed -E 's/[^a-z0-9]+/-/g; s/^-+//' | LC_ALL=C cut -c1-63 | LC_ALL=C sed -E 's/-+$//')
            if [ -z "$NORMALIZED_BRANCH" ] || [ "$NORMALIZED_BRANCH" = "master" ]; then
                echo "Invalid PHP target branch '${LIBRARY_TARGET_BRANCH}' (normalized to '${NORMALIZED_BRANCH}')" >&2
                exit 1
            fi
        fi
    else
        echo "Don't know how to load version ${VERSION:-} for $TARGET" >&2
        exit 1
    fi

    rm -rf ./*.tar.gz ./datadog-setup.php ./temp
    trap 'rm -rf ./temp' EXIT
    mkdir -p temp

    if [ "${VERSION}" = 'prod' ]; then
        ../utils/scripts/docker_base_image.sh ghcr.io/datadog/dd-trace-php/dd-library-php:latest ./temp
    else
        case "${DOCKER_DEFAULT_PLATFORM:-${DOCKER_PLATFORM:-$(uname -m)}}" in
            *arm64*|*aarch64*) PHP_ARCH="aarch64" ;;
            *amd64*|*x86_64*) PHP_ARCH="x86_64" ;;
            *) PHP_ARCH=$(uname -m) ;;
        esac

        PHP_S3_BASE="https://s3.us-east-1.amazonaws.com/dd-trace-php-builds"
        if [ -n "$NORMALIZED_BRANCH" ]; then
            SETUP_URL="${PHP_S3_BASE}/branches/${NORMALIZED_BRANCH}/datadog-setup.php"
            TARBALL_BASE="${PHP_S3_BASE}/branches/${NORMALIZED_BRANCH}"
        else
            SETUP_URL="${PHP_S3_BASE}/latest/datadog-setup.php"
            TARBALL_BASE="${PHP_S3_BASE}"
        fi

        echo "Downloading datadog-setup.php from: ${SETUP_URL}"
        curl --retry 3 --retry-delay 5 --retry-connrefused --retry-all-errors --fail --location --silent --show-error --output ./temp/datadog-setup.php "${SETUP_URL}"
        echo "datadog-setup.php downloaded"

        VERSION_HASH=$(sed -nE \
            -e "s/.*define\('RELEASE_VERSION', urlencode\('([^']+)'\)\).*/\1/p" \
            -e "s/.*const RELEASE_VERSION = '([^']+)'.*/\1/p" \
            ./temp/datadog-setup.php)
        VERSION_HASH=${VERSION_HASH%%$'\n'*}
        if [ -z "$VERSION_HASH" ] || [ "$VERSION_HASH" = "@release_version@" ]; then
            echo "Failed to extract VERSION_HASH from datadog-setup.php" >&2
            exit 1
        fi

        VERSION_HASH_ENCODED=${VERSION_HASH//+/%2B}
        URL="${TARBALL_BASE}/${VERSION_HASH_ENCODED}/dd-library-php-${VERSION_HASH_ENCODED}-${PHP_ARCH}-linux-gnu.tar.gz"
        echo "Downloading dd-library-php from: $URL"
        curl --retry 3 --retry-delay 5 --retry-connrefused --retry-all-errors --fail --location --silent --show-error --output "./temp/dd-library-php-${VERSION_HASH}-${PHP_ARCH}-linux-gnu.tar.gz" "$URL"
        echo "dd-library-php ${PHP_ARCH} downloaded"
    fi

    mv ./temp/dd-library-php*.tar.gz . && mv ./temp/datadog-setup.php . && rm -rf ./temp

elif [ "$TARGET" = "golang" ]; then
    assert_version_is_dev
    rm -rf golang-load-from-go-get
    set -o pipefail

    LIBRARY_TARGET_BRANCH="${LIBRARY_TARGET_BRANCH:-main}"
    echo "load last commit on $LIBRARY_TARGET_BRANCH for DataDog/dd-trace-go"
    COMMIT_ID=$(resolve_git_branch_sha "https://github.com/DataDog/dd-trace-go" "$LIBRARY_TARGET_BRANCH")

    echo "Using github.com/DataDog/dd-trace-go/v2@$COMMIT_ID"
    {
        echo "github.com/DataDog/dd-trace-go/v2@$COMMIT_ID"
        echo "github.com/DataDog/dd-trace-go/contrib/database/sql/v2@$COMMIT_ID"
        echo "github.com/DataDog/dd-trace-go/contrib/net/http/v2@$COMMIT_ID"
        echo "github.com/DataDog/dd-trace-go/contrib/google.golang.org/grpc/v2@$COMMIT_ID"
        echo "github.com/DataDog/dd-trace-go/contrib/99designs/gqlgen/v2@$COMMIT_ID"
        echo "github.com/DataDog/dd-trace-go/contrib/gin-gonic/gin/v2@$COMMIT_ID"
        echo "github.com/DataDog/dd-trace-go/contrib/graphql-go/graphql/v2@$COMMIT_ID"
        echo "github.com/DataDog/dd-trace-go/contrib/graph-gophers/graphql-go/v2@$COMMIT_ID"
        echo "github.com/DataDog/dd-trace-go/contrib/go-chi/chi.v5/v2@$COMMIT_ID"
        echo "github.com/DataDog/dd-trace-go/contrib/IBM/sarama/v2@$COMMIT_ID"
        echo "github.com/DataDog/dd-trace-go/contrib/labstack/echo.v4/v2@$COMMIT_ID"
        echo "github.com/DataDog/dd-trace-go/contrib/sirupsen/logrus/v2@$COMMIT_ID"
    } > golang-load-from-go-get

    echo "Using github.com/DataDog/orchestrion@latest"
    echo "github.com/DataDog/orchestrion@latest" > orchestrion-load-from-go-get

    # envoy integration
    echo "Using ghcr.io/datadog/dd-trace-go/service-extensions-callout:dev"
    echo "ghcr.io/datadog/dd-trace-go/service-extensions-callout:dev" > golang-service-extensions-callout-image

    # haproxy integration
    echo "Using ghcr.io/datadog/dd-trace-go/haproxy-spoa:dev"
    echo "ghcr.io/datadog/dd-trace-go/haproxy-spoa:dev" > golang-haproxy-spoa-image

    # azure apim integration
    echo "Using ghcr.io/datadog/dd-trace-go/apim-callout:dev"
    echo "ghcr.io/datadog/dd-trace-go/apim-callout:dev" > golang-apim-callout-image

elif [ "$TARGET" = "cpp" ]; then
    assert_version_is_dev
    # PROFILER: The main version is stored in s3, though we can not access this in CI
    # Not handled for now for system-tests. this handles artifact for parametric
    LIBRARY_TARGET_BRANCH="${LIBRARY_TARGET_BRANCH:-main}"
    echo "https://github.com/DataDog/dd-trace-cpp@$LIBRARY_TARGET_BRANCH" > cpp-load-from-git
    echo "Using $(cat cpp-load-from-git)"

elif [ "$TARGET" = "cpp_httpd" ]; then
    assert_version_is_dev
    get_github_action_artifact "DataDog/httpd-datadog" "dev.yml" "main" "mod_datadog_artifact" "mod_datadog.so"

elif [ "$TARGET" = "cpp_kong" ]; then
    assert_version_is_dev
    LIBRARY_TARGET_BRANCH="${LIBRARY_TARGET_BRANCH:-main}"
    echo "Cloning kong-plugin-ddtrace branch ${LIBRARY_TARGET_BRANCH}"
    git clone --depth 1 --branch "$LIBRARY_TARGET_BRANCH" \
        https://github.com/DataDog/kong-plugin-ddtrace.git kong-plugin-ddtrace
    echo "Using kong-plugin-ddtrace@$(git -C kong-plugin-ddtrace rev-parse --short HEAD)"

elif [ "$TARGET" = "cpp_nginx" ]; then
    assert_version_is_dev
    get_github_action_artifact "DataDog/nginx-datadog" "system-tests.yml" "master" "binaries" "binaries.zip" "false"

elif [ "$TARGET" = "agent" ]; then
    assert_version_is_dev
    AGENT_TARGET_BRANCH="${AGENT_TARGET_BRANCH:-master-py3}"
    echo "datadog/agent-dev:$AGENT_TARGET_BRANCH" > agent-image
    echo "Using $(cat agent-image) image"
    # Scenarios with the full agent (bundled DDOT) read agent-image-full. Only master publishes a full image on each
    # commit: branch builds publish <slug>-full on a manual job only, so they keep datadog/agent:latest-full
    if [ "$AGENT_TARGET_BRANCH" = "master-py3" ]; then
        echo "datadog/agent-dev:master-py3-full" > agent-image-full
        echo "Using $(cat agent-image-full) image for the full agent"
    fi

elif [ "$TARGET" = "nodejs" ]; then
    assert_version_is_dev

    LIBRARY_TARGET_BRANCH="${LIBRARY_TARGET_BRANCH:-master}"
    # NPM builds the package, so we put a trigger file that tells install script to get package from github#master
    echo "DataDog/dd-trace-js#$LIBRARY_TARGET_BRANCH" > nodejs-load-from-npm
    echo "Using $(cat nodejs-load-from-npm)"

elif [ "$TARGET" = "rust" ]; then
    assert_version_is_dev

    LIBRARY_TARGET_BRANCH="${LIBRARY_TARGET_BRANCH:-main}"
    echo "$LIBRARY_TARGET_BRANCH" > rust-load-from-git
    echo "Using $(cat rust-load-from-git)"

elif [ "$TARGET" = "waf_rule_set_v1" ]; then
    exit 1

elif [ "$TARGET" = "waf_rule_set_v2" ]; then
    assert_version_is_dev
    assert_target_branch_is_not_set
    curl --retry 3 --retry-delay 5 --retry-connrefused --retry-all-errors --fail --silent \
        -H "Authorization: token $GITHUB_TOKEN" \
        -H "Accept: application/vnd.github.v3.raw" \
        --output "waf_rule_set.json" \
        https://api.github.com/repos/DataDog/appsec-event-rules/contents/build/recommended.json

elif [ "$TARGET" = "waf_rule_set" ]; then
    assert_version_is_dev
    assert_target_branch_is_not_set
    curl --retry 3 --retry-delay 5 --retry-connrefused --retry-all-errors --fail --output "waf_rule_set.json" \
        -H "Authorization: token $GITHUB_TOKEN" \
        -H "Accept: application/vnd.github.v3.raw" \
        https://api.github.com/repos/DataDog/appsec-event-rules/contents/build/recommended.json

elif [ "$TARGET" = "python_lambda" ]; then
    assert_version_is_dev

    LIBRARY_TARGET_BRANCH="${LIBRARY_TARGET_BRANCH:-main}"
    get_github_action_artifact "DataDog/datadog-lambda-python" "build_layer.yml" "$LIBRARY_TARGET_BRANCH" "datadog-lambda-python-3.13-amd64" "datadog_lambda_py-amd64-3.13.zip" "false"

elif [ "$TARGET" = "nodejs_lambda" ]; then
    assert_version_is_dev

    LIBRARY_TARGET_BRANCH="${LIBRARY_TARGET_BRANCH:-main}"
    get_github_action_artifact "DataDog/datadog-lambda-js" "build_layer.yml" "$LIBRARY_TARGET_BRANCH" "datadog_lambda_node18.12" "datadog_lambda_node18.12.zip" "false"

elif [ "$TARGET" = "ruby_lambda" ]; then
    assert_version_is_dev

    LIBRARY_TARGET_BRANCH="${LIBRARY_TARGET_BRANCH:-main}"
    echo "Cloning datadog-lambda-rb branch ${LIBRARY_TARGET_BRANCH}"
    rm -rf datadog-lambda-rb
    git clone --depth 1 --branch "$LIBRARY_TARGET_BRANCH" \
        https://github.com/DataDog/datadog-lambda-rb.git datadog-lambda-rb
    echo "Using datadog-lambda-rb@$(git -C datadog-lambda-rb rev-parse --short HEAD)"

elif [ "$TARGET" = "otel_collector" ]; then
    assert_version_is_dev
    assert_target_branch_is_not_set

    echo "otel/opentelemetry-collector-contrib:nightly" > otel_collector-image
    echo "Using $(cat otel_collector-image) image"

else
    echo "Unknown target: $1"
    exit 1
fi;
