#!/bin/bash
#
# Installs datadog-opentelemetry (from /binaries/dd-trace-rs if present,
# otherwise crates.io) into the weblog, then re-pins the rest of the
# OpenTelemetry dependency graph to match.
#
# Why: datadog-opentelemetry, the plain opentelemetry* crates, and the
# OTel-consuming contrib crate (tracing-opentelemetry) must all resolve to the
# same `opentelemetry` minor version, or cargo links two copies side by side
# and half the app silently gets a no-op tracer/propagator.
# Since datadog-opentelemetry's required OTel minor moves with dd-trace-rs (and
# can differ between a released version and a local/git checkout), we can't just
# pin it statically in Cargo.toml: we install it first, inspect what OTel minor
# `cargo metadata` says it actually resolved to, then re-pin every other
# OTel-related crate to that minor (align_opentelemetry), and finally fail the
# build if `cargo metadata` still reports more than one `opentelemetry` version
# (check_single_opentelemetry_version). Every crate involved is published on
# crates.io, so there is no git-only dependency to select a rev for by hand.

# pipefail: a failing `cargo metadata` must not look like an empty `jq` result
set -euo pipefail

cd /usr/app

REPO_URL=https://github.com/DataDog/dd-trace-rs

fail() {
    echo "error: $*" >&2
    exit 1
}

if [ -e /binaries/rust-load-from-git ]; then
    rev_or_branch=$(</binaries/rust-load-from-git)

    echo "Clone $REPO_URL -b $rev_or_branch into /binaries/dd-trace-rs"
    if ! git clone -b "$rev_or_branch" "$REPO_URL" /binaries/dd-trace-rs >/dev/null 2>&1; then
        fail "could not clone dd-trace-rs ref '$rev_or_branch'. Check that the ref exists and is accessible."
    fi
fi

if [ -e /binaries/dd-trace-rs ]; then
    echo "install from /binaries/datadog-opentelemetry with metrics-http, metrics-grpc, logs-http and logs-grpc features"

    cd /binaries/dd-trace-rs

    # get the version from the cargo.lock
    if ! current_version=$(cargo metadata --no-deps --format-version 1 \
        | jq -r '.packages[] | select(.name == "datadog-opentelemetry") | .version'); then
        fail "could not inspect datadog-opentelemetry in /binaries/dd-trace-rs."
    fi

    # Derive a dev version that sorts right after the checked-out one:
    # - release MAJOR.MINOR.PATCH        -> MAJOR.MINOR.(PATCH+1)-dev  (e.g. 0.6.0 -> 0.6.1-dev)
    # - pre-release MAJOR.MINOR.PATCH-PRE -> MAJOR.MINOR.PATCH-PRE.dev  (e.g. 0.7.0-rc.1 -> 0.7.0-rc.1.dev)
    # A pre-release keeps its base version, so it still sorts before the final release.
    if [[ "$current_version" =~ ^([0-9]+)\.([0-9]+)\.([0-9]+)(-([0-9A-Za-z.-]+))?$ ]]; then
        major="${BASH_REMATCH[1]}"
        minor="${BASH_REMATCH[2]}"
        patch="${BASH_REMATCH[3]}"
        pre_release="${BASH_REMATCH[5]}"
    else
        fail "could not read a MAJOR.MINOR.PATCH[-PRERELEASE] datadog-opentelemetry version from /binaries/dd-trace-rs (got '$current_version')."
    fi

    if [[ -n "$pre_release" ]]; then
        dev_version="${major}.${minor}.${patch}-${pre_release}.dev"
    else
        dev_version="${major}.${minor}.$((patch + 1))-dev"
    fi

    if [ -e /binaries/dd-trace-rs/.git ]; then
        dev_version="${dev_version}+$(git -C /binaries/dd-trace-rs rev-parse --short HEAD)"
    fi

    echo "generating dev version $dev_version from $current_version"
    # cargo release requires a git repo; use sed to rewrite the workspace version directly
    sed -i "s/^version = \"${current_version}\"/version = \"${dev_version}\"/" /binaries/dd-trace-rs/Cargo.toml

    # Internal workspace path deps (e.g. datadog-telemetry-api) pin the shared
    # workspace version in [workspace.dependencies]. Bump those requirements too,
    # otherwise datadog-opentelemetry inherits a requirement like "^0.6.0" that can
    # never match the bumped pre-release version ("0.6.1-dev"), and `cargo add
    # --path` fails with `failed to select a version for the requirement ...`.
    sed -i "/path = \"/s/version = \"${current_version}\"/version = \"${dev_version}\"/g" /binaries/dd-trace-rs/Cargo.toml

    cd /usr/app
    if ! cargo add datadog-opentelemetry --path /binaries/dd-trace-rs/datadog-opentelemetry --features metrics-http,metrics-grpc,logs-http,logs-grpc >/dev/null 2>&1; then
        fail "could not install datadog-opentelemetry from /binaries/dd-trace-rs. Check that the checkout contains that package."
    fi
else
    echo "install from crates.io with metrics-http, metrics-grpc, logs-http and logs-grpc features"

    # remove previous dependency on datadog-opentelemetry and add the new one from crates.io
    cargo remove datadog-opentelemetry >/dev/null 2>&1 || true
    if ! cargo add datadog-opentelemetry --features metrics-http,metrics-grpc,logs-http,logs-grpc >/dev/null 2>&1; then
        fail "could not install datadog-opentelemetry from crates.io. Check network access and the selected package version."
    fi
fi

OTEL_DEPS=(
    opentelemetry
    opentelemetry_sdk
    opentelemetry-http
    opentelemetry-stdout
    opentelemetry-semantic-conventions
)
# align the opentelemetry deps with whatever datadog-opentelemetry resolved to
align_opentelemetry() {
    local metadata ddtrace_package_id otel_package_id otel_version otel_minor

    for dep in "${OTEL_DEPS[@]}"; do
        cargo remove "$dep" >/dev/null 2>&1 || true
    done

    # Read the OpenTelemetry version that datadog-opentelemetry actually resolved to (looking at the first opentelemetry package in the graph is ambiguous if a conflicting version is present).
    if ! metadata=$(cargo metadata --format-version 1); then
        fail "could not resolve dependencies after installing datadog-opentelemetry. Use a tracer revision compatible with Axum's OpenTelemetry dependencies."
    fi

    ddtrace_package_id=$(jq -r '[.packages[] | select(.name == "datadog-opentelemetry") | .id] | if length == 1 then .[0] else empty end' <<<"$metadata")
    if [[ -z "$ddtrace_package_id" ]]; then
        fail "could not identify the selected datadog-opentelemetry package in the dependency graph."
    fi

    otel_package_id=$(jq -r --arg package_id "$ddtrace_package_id" '[.resolve.nodes[] | select(.id == $package_id) | .deps[] | select(.name == "opentelemetry") | .pkg] | unique | if length == 1 then .[0] else empty end' <<<"$metadata")
    if [[ -z "$otel_package_id" ]]; then
        fail "could not identify the OpenTelemetry version required by datadog-opentelemetry."
    fi

    otel_version=$(jq -r --arg package_id "$otel_package_id" '[.packages[] | select(.id == $package_id) | .version] | if length == 1 then .[0] else empty end' <<<"$metadata")

    if [[ ! "$otel_version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        fail "could not determine a valid OpenTelemetry version from datadog-opentelemetry."
    fi

    # pin to the matching minor and let cargo pick each crate's patch version
    otel_minor="${otel_version%.*}"
    echo "aligning OpenTelemetry dependencies to ~${otel_minor} (datadog-opentelemetry uses ${otel_version})"

    if ! cargo add "opentelemetry@~${otel_minor}" --features logs >/dev/null 2>&1 \
        || ! cargo add "opentelemetry_sdk@~${otel_minor}" --features logs >/dev/null 2>&1 \
        || ! cargo add "opentelemetry-http@~${otel_minor}" >/dev/null 2>&1 \
        || ! cargo add "opentelemetry-stdout@~${otel_minor}" --features trace,logs >/dev/null 2>&1 \
        || ! cargo add "opentelemetry-semantic-conventions@~${otel_minor}" >/dev/null 2>&1; then
        fail "could not align Axum's OpenTelemetry dependencies to ~${otel_minor}. Update the Axum compatibility pins and retry."
    fi

    # Contrib crate that must track the same OpenTelemetry minor, derived from
    # ${otel_minor} via tracing-opentelemetry's version offset.
    local otel_minor_num tracing_otel_minor
    otel_minor_num="${otel_minor#*.}"               # "0.32" -> "32"

    # otel 0.M -> tracing-opentelemetry 0.(M+1)
    tracing_otel_minor="0.$((otel_minor_num + 1))"

    echo "aligning contrib crates: tracing-opentelemetry ~${tracing_otel_minor}"

    cargo remove tracing-opentelemetry >/dev/null 2>&1 || true
    if ! cargo add "tracing-opentelemetry@~${tracing_otel_minor}" >/dev/null 2>&1; then
        fail "no tracing-opentelemetry ~${tracing_otel_minor} on crates.io (needed for OpenTelemetry ${otel_minor}). Wait for that release or pin datadog-opentelemetry to a compatible OTel minor."
    fi
}
align_opentelemetry

# Installs the datadog-telemetry-api crate (the runtime sampling-decision API)
# as a direct dependency of the app when the selected datadog-opentelemetry
# ships it, and enables the app's `manual-sampling` feature so the
# manual_keep/manual_drop endpoints call set_sampling_decision. When the
# installed datadog-opentelemetry predates the API, any leftover direct
# dependency is removed and the feature stays off, so the same app sources
# build against both old and new datadog-opentelemetry.
install_datadog_telemetry_api() {
    local api_installed=0

    if [ -d /binaries/dd-trace-rs/datadog-telemetry-api ]; then
        echo "install datadog-telemetry-api from /binaries/dd-trace-rs"
        if cargo add datadog-telemetry-api --path /binaries/dd-trace-rs/datadog-telemetry-api >/dev/null 2>&1; then
            api_installed=1
        else
            fail "could not install datadog-telemetry-api from /binaries/dd-trace-rs. Check that the checkout contains that package."
        fi
    else
        # Released datadog-opentelemetry: add datadog-telemetry-api only when the
        # resolved datadog-opentelemetry already pulls it in, pinned to the
        # resolved version: the API installs a process-global that must be the
        # exact same crate instance as the tracer's, or set_sampling_decision is
        # a silent no-op.
        local metadata api_version
        # a failing `cargo metadata` must stop the build, not look like a tracer without the API
        if ! metadata=$(cargo metadata --format-version 1); then
            fail "could not inspect the dependency graph to look for datadog-telemetry-api."
        fi
        api_version=$(jq -r '[.packages[] | select(.name == "datadog-telemetry-api") | .version] | unique | if length == 1 then .[0] else empty end' <<<"$metadata")
        if [ -n "${api_version}" ]; then
            echo "install datadog-telemetry-api@${api_version} from crates.io"
            if cargo add "datadog-telemetry-api@=${api_version}" >/dev/null 2>&1; then
                api_installed=1
            else
                fail "could not install datadog-telemetry-api@=${api_version} from crates.io. Check network access and the selected package version."
            fi
        else
            # No datadog-telemetry-api in the graph: make sure it is not a direct
            # dependency either, so the apps use their no-op fallbacks.
            cargo remove datadog-telemetry-api >/dev/null 2>&1 || true
        fi
    fi

    # Flip the feature declaring whether the sampling-decision API is available
    # (see the [features] section of the apps' Cargo.toml).
    if [[ "${api_installed}" == 1 ]]; then
        sed -i 's/^default = \[\]$/default = ["manual-sampling"]/' /usr/app/Cargo.toml
    else
        sed -i 's/^default = \["manual-sampling"\]$/default = []/' /usr/app/Cargo.toml
    fi
}
install_datadog_telemetry_api

# Enables the app's `ffe` feature (the feature flags endpoints) and the
# tracer's `feature-flags` feature when the installed datadog-opentelemetry
# provides it, so the same app sources build against releases without it.
install_feature_flags() {
    local metadata has_feature version
    if ! metadata=$(cargo metadata --format-version 1); then
        fail "could not inspect the dependency graph to look for the feature-flags feature."
    fi
    has_feature=$(jq -r '[.packages[] | select(.name == "datadog-opentelemetry") | .features | has("feature-flags")] | any' <<<"$metadata")
    if [[ "${has_feature}" != "true" ]]; then
        echo "datadog-opentelemetry has no feature-flags feature: feature flags endpoints are disabled"
        return
    fi

    echo "enable datadog-opentelemetry feature-flags"
    if [ -e /binaries/dd-trace-rs ]; then
        cargo add datadog-opentelemetry --path /binaries/dd-trace-rs/datadog-opentelemetry --features feature-flags >/dev/null 2>&1 \
            || fail "could not enable feature-flags on datadog-opentelemetry from /binaries/dd-trace-rs."
    else
        version=$(jq -r '[.packages[] | select(.name == "datadog-opentelemetry") | .version] | first' <<<"$metadata")
        cargo add "datadog-opentelemetry@=${version}" --features feature-flags >/dev/null 2>&1 \
            || fail "could not enable feature-flags on datadog-opentelemetry@=${version}."
    fi
    sed -i -E 's/^default = \[\]$/default = ["ffe"]/; t; s/^default = \[(.+)\]$/default = [\1, "ffe"]/' /usr/app/Cargo.toml
}
install_feature_flags

# Fails the build if more than one version of `opentelemetry` resolves in the
# dependency graph, since duplicate versions link as distinct types with
# separate `global::*` state, silently producing no-op tracers/propagators.
check_single_opentelemetry_version() {
    local versions
    if ! versions=$(cargo metadata --format-version 1 \
        | jq -r '[.packages[] | select(.name == "opentelemetry") | .version] | unique | .[]'); then
        fail "could not inspect the resolved OpenTelemetry dependency graph."
    fi

    if [[ $(echo "$versions" | grep -c .) -gt 1 ]]; then
        fail "incompatible OpenTelemetry versions resolved: ${versions//$'\n'/, }. align_opentelemetry() re-pins every published peer crate (opentelemetry*, tracing-opentelemetry) to whatever datadog-opentelemetry resolves, so a mismatch here means one of them has no release on that opentelemetry minor yet — usually the tracing-opentelemetry version. Use a dd-trace-rs revision on a supported opentelemetry minor."
    fi
}
check_single_opentelemetry_version
