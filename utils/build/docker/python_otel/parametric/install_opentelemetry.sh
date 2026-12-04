#!/bin/bash
# Installs the dependencies of the app, and the tested OpenTelemetry SDK (opentelemetry.txt): its latest release, or
# the commits listed by a python_otel-load-from-git file in binaries/ (one "<repository> <commit>" per line, written by
# utils/scripts/load-binary.sh python_otel).

set -euo pipefail

cd /binaries

if [ ! -e python_otel-load-from-git ]; then
    python3.11 -m pip install --no-cache-dir -r requirements.txt -r opentelemetry.txt
    exit 0
fi

sources=$(mktemp -d)
while read -r repository commit; do
    echo "Load $repository@$commit"
    mkdir -p "$sources/$repository"
    archive="$sources/$(basename "$repository").tar.gz"
    curl --fail --location --silent --show-error --retry 3 --retry-delay 5 --retry-all-errors --output "$archive" \
        "https://codeload.github.com/$repository/tar.gz/$commit"
    tar -xzf "$archive" --strip-components 1 -C "$sources/$repository"
done < python_otel-load-from-git

packages=()
while read -r name; do
    if [[ -z "$name" || "$name" == \#* ]]; then
        continue
    fi
    mapfile -t directories < <(find "$sources" -path "*/$name/pyproject.toml" -printf '%h\n')
    if [ "${#directories[@]}" -ne 1 ]; then
        echo "ERROR: expected one $name package in the sources of python_otel-load-from-git, found ${#directories[@]}" >&2
        exit 1
    fi
    packages+=("${directories[0]}")
done < opentelemetry.txt

# All in one command: the packages of the sources require each other's development versions
python3.11 -m pip install --no-cache-dir -r requirements.txt "${packages[@]}"
rm -rf "$sources"
