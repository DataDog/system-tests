#!/usr/bin/env bash
# Fix, or check with --check, everything the system-tests CI lints: see docs/edit/format.md
set -eu
cd "$(dirname "$0")"

# system-tests only supports python 3.12, also provided by the nix shell
if ! command -v python3.12 &> /dev/null; then
    echo "ERROR: python3.12 is required to run system-tests, and was not found." >&2
    echo "Install python 3.12 (see README.md)" >&2
    exit 1
fi
exec python3.12 utils/format/bootstrap.py "$@"
