#!/bin/bash
# Prints the CMake arguments that make dd-trace-cpp use the dependencies downloaded in the base image
# (see parametric.base.Dockerfile), instead of downloading them from GitHub.
# A dependency is used only if dd-trace-cpp still pins the same URL. Otherwise, CMake downloads it.

set -eu

deps_dir=/fetchcontent-deps

grep -v '^#' "$deps_dir/deps.txt" | while read -r name url _sha256; do
    if grep -rqF "$url" /binaries/dd-trace-cpp/cmake; then
        echo "-DFETCHCONTENT_SOURCE_DIR_${name^^}=$deps_dir/$name"
    else
        echo "WARNING: dd-trace-cpp does not use $url anymore, CMake will download $name." \
            "Update utils/build/docker/cpp/parametric.fetchcontent-deps.txt" >&2
    fi
done
