#!/usr/bin/env bash
# Fix, or check with --check, everything the system-tests CI lints: see docs/edit/format.md
set -eu
cd "$(dirname "$0")"
exec python3 utils/scripts/format.py "$@"
